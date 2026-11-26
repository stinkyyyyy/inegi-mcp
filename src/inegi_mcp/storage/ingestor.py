"""Safe streaming ZIP archive extractor and CSV/DBF DuckDB ingestor."""

from __future__ import annotations

import asyncio
import csv
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from dbfread import DBF

from inegi_mcp.errors import InegiError
from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine, sanitize_identifier

DICT_KEY_CANDIDATES = ("nemonico", "columna", "campo", "variable", "clave", "codigo")
DICT_DESC_CANDIDATES = ("indicador", "descripcion", "nombre_campo", "etiqueta", "nombre", "definicion")


def _norm_header(h: str) -> str:
    return (
        h.strip()
        .lower()
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ü", "u")
        .replace("ñ", "n")
    )


def _safe_extract_zip(zip_path: Path, dest_dir: Path, *, max_depth: int = 1) -> list[Path]:
    """Extract a ZIP archive safely into dest_dir (zip-slip guarded)."""
    extracted: list[Path] = []
    dest_resolved = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = (dest_dir / info.filename).resolve()
            if not target.is_relative_to(dest_resolved):
                raise InegiError(f"Blocked unsafe ZIP member path: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while chunk := src.read(1024 * 64):
                    dst.write(chunk)
            if target.suffix.lower() == ".zip" and max_depth > 0 and zipfile.is_zipfile(target):
                nested_dir = target.with_suffix("")
                nested_dir.mkdir(parents=True, exist_ok=True)
                extracted.extend(_safe_extract_zip(target, nested_dir, max_depth=max_depth - 1))
            else:
                extracted.append(target)
    return extracted


def _parse_dictionary_csv(csv_path: Path) -> list[tuple[str, str, dict[str, Any] | None]]:
    """Parse INEGI diccionario_de_datos CSV into (column_name, description, metadata) entries."""
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            with csv_path.open("r", encoding=enc, errors="strict", newline="") as fh:
                sample = fh.read(4096)
                fh.seek(0)
                if not sample.strip():
                    return []
                reader = csv.DictReader(fh)
                if not reader.fieldnames:
                    return []
                norm_fields = {_norm_header(f): f for f in reader.fieldnames if f}
                key_col = next((norm_fields[k] for k in DICT_KEY_CANDIDATES if k in norm_fields), None)
                desc_col = next((norm_fields[k] for k in DICT_DESC_CANDIDATES if k in norm_fields), None)
                if not key_col or not desc_col:
                    # Fallback: try finding substring matches
                    for nf, orig in norm_fields.items():
                        if not key_col and any(k in nf for k in DICT_KEY_CANDIDATES):
                            key_col = orig
                        if not desc_col and any(k in nf for k in DICT_DESC_CANDIDATES):
                            desc_col = orig
                if not key_col or not desc_col:
                    return []

                entries: list[tuple[str, str, dict[str, Any] | None]] = []
                seen: set[str] = set()
                for row in reader:
                    col_name = (row.get(key_col) or "").strip()
                    desc = (row.get(desc_col) or "").strip()
                    if not col_name or not desc or col_name.lower() in seen:
                        continue
                    seen.add(col_name.lower())
                    extra = {
                        k: v.strip()
                        for k, v in row.items()
                        if k and k not in (key_col, desc_col) and isinstance(v, str) and v.strip()
                    }
                    entries.append((col_name, desc, extra or None))
                return entries
        except UnicodeDecodeError:
            continue
    return []


def _convert_dbf_to_csv(dbf_path: Path, out_csv: Path) -> int:
    """Stream a legacy DBF file to UTF-8 CSV so DuckDB can ingest it with auto-typing."""
    table = DBF(str(dbf_path), encoding="cp1252", char_decode_errors="replace", load=False)
    field_names = list(table.field_names)
    row_count = 0
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(field_names)
        for rec in table:
            writer.writerow([rec.get(name) for name in field_names])
            row_count += 1
    return row_count


def _classify_files(files: list[Path]) -> tuple[list[Path], list[Path], list[Path]]:
    """Split extracted files into (data_csvs, data_dbfs, dictionary_csvs)."""
    dict_csvs: list[Path] = []
    all_csvs: list[Path] = []
    all_dbfs: list[Path] = []

    for f in files:
        lower_path = f.as_posix().lower()
        suf = f.suffix.lower()
        if suf == ".csv":
            if any(k in lower_path for k in ("diccionario", "fd_", "catalogos", "catalogo_de_datos")):
                dict_csvs.append(f)
            elif "metadatos" in lower_path:
                continue
            else:
                all_csvs.append(f)
        elif suf == ".dbf":
            all_dbfs.append(f)

    # Prefer files inside conjunto_de_datos if present
    conjunto_csvs = [p for p in all_csvs if "conjunto_de_datos" in p.as_posix().lower()]
    data_csvs = conjunto_csvs if conjunto_csvs else all_csvs

    # Only fall back to DBF for stems without a CSV equivalent
    csv_stems = {p.stem.lower() for p in data_csvs}
    data_dbfs = [p for p in all_dbfs if p.stem.lower() not in csv_stems]
    return data_csvs, data_dbfs, dict_csvs


class ArchiveIngestor:
    """Downloads INEGI ZIP archives and loads CSV/DBF tables + dictionaries into DuckDB."""

    def __init__(
        self,
        engine: DuckDBEngine,
        http: InegiHttpClient,
        downloads_dir: Path,
        staging_dir: Path,
        max_download_mb: int = 500,
    ) -> None:
        self.engine = engine
        self.http = http
        self.downloads_dir = downloads_dir
        self.staging_dir = staging_dir
        self.max_download_mb = max_download_mb

    async def ingest_zip_url(
        self,
        url: str,
        dataset_id: str,
        *,
        program: str = "custom",
        period: str = "",
        table_prefix: str | None = None,
        force: bool = False,
        notes: str = "",
    ) -> dict[str, Any]:
        """Download, extract, and load an INEGI ZIP archive into DuckDB."""
        existing = self.engine.get_ingested_dataset(dataset_id)
        if existing and not force:
            tables = existing.get("tables", [])
            if tables and all(self.engine.table_exists(t["table_name"]) for t in tables):
                return {**existing, "cached": True}

        slug = re.sub(r"[^a-zA-Z0-9._-]", "_", dataset_id)
        zip_dest = self.downloads_dir / f"{slug}.zip"
        await self.http.download_file(url, zip_dest, max_mb=self.max_download_mb, force=force)
        size_bytes = zip_dest.stat().st_size

        def _process_zip() -> dict[str, Any]:
            self.staging_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.staging_dir, prefix=f"{slug}_") as tmp:
                stage_path = Path(tmp)
                extracted = _safe_extract_zip(zip_dest, stage_path)
                data_csvs, data_dbfs, dict_csvs = _classify_files(extracted)

                if not data_csvs and not data_dbfs:
                    raise InegiError(
                        f"Archive {url} contained no CSV or DBF data tables "
                        f"(found extensions: {sorted({p.suffix.lower() for p in extracted})})."
                    )

                # Parse all dictionary files in the archive
                dict_entries: list[tuple[str, str, dict[str, Any] | None]] = []
                for dpath in dict_csvs:
                    dict_entries.extend(_parse_dictionary_csv(dpath))

                # Convert any DBF-only tables to temporary UTF-8 CSVs
                csv_load_targets: list[tuple[Path, str]] = []
                for p in data_csvs:
                    csv_load_targets.append((p, "csv"))
                for dbf_path in data_dbfs:
                    conv_csv = stage_path / f"_dbf_{dbf_path.stem}.csv"
                    _convert_dbf_to_csv(dbf_path, conv_csv)
                    csv_load_targets.append((conv_csv, "dbf"))

                loaded_tables: list[dict[str, Any]] = []
                total_rows = 0
                dict_count_total = 0

                prefix_clean = sanitize_identifier(table_prefix) if table_prefix else None
                for idx, (src_csv, src_kind) in enumerate(csv_load_targets):
                    raw_stem = src_csv.stem.removeprefix("_dbf_")
                    base_name = sanitize_identifier(raw_stem)
                    if prefix_clean:
                        # Avoid duplicating prefix if stem already starts with it or if single table
                        if len(csv_load_targets) == 1:
                            tname = prefix_clean
                        elif base_name.startswith(prefix_clean):
                            tname = base_name
                        else:
                            tname = sanitize_identifier(f"{prefix_clean}_{base_name}")
                    else:
                        tname = base_name

                    if any(t["table_name"] == tname for t in loaded_tables):
                        tname = sanitize_identifier(f"{tname}_{idx}")

                    self._load_csv_into_duckdb(src_csv, tname)
                    cnt_row = self.engine.query_internal(f'SELECT count(*) AS cnt FROM "{tname}"')
                    rcount = int(cnt_row[0]["cnt"]) if cnt_row else 0
                    cols_info = self.engine.query_internal(f'DESCRIBE "{tname}"')
                    col_names = {c["column_name"].lower() for c in cols_info}

                    # Index matching dictionary entries for this table's actual columns
                    matching_dict = [
                        entry for entry in dict_entries if entry[0].lower() in col_names
                    ]
                    dict_count_total += self.engine.upsert_dictionary_entries(tname, matching_dict)

                    total_rows += rcount
                    loaded_tables.append(
                        {
                            "table_name": tname,
                            "source_format": src_kind,
                            "source_file": src_csv.name.removeprefix("_dbf_"),
                            "row_count": rcount,
                            "column_count": len(cols_info),
                        }
                    )

                self.engine.record_ingested_dataset(
                    dataset_id=dataset_id,
                    source_url=url,
                    program=program,
                    period=period,
                    tables=loaded_tables,
                    row_count=total_rows,
                    size_bytes=size_bytes,
                    notes=notes,
                )

                return {
                    "dataset_id": dataset_id,
                    "source_url": url,
                    "program": program,
                    "period": period,
                    "cached": False,
                    "size_bytes": size_bytes,
                    "row_count": total_rows,
                    "tables": loaded_tables,
                    "dictionary_entries_indexed": dict_count_total,
                    "notes": notes,
                }

        return await asyncio.to_thread(_process_zip)

    def _load_csv_into_duckdb(self, csv_path: Path, table_name: str) -> None:
        """Load a CSV into DuckDB with strict utf-8 -> latin-1 fallback before ignore_errors."""
        path_str = str(csv_path)
        attempts = [
            "encoding='utf-8', header=true, auto_detect=true, sample_size=20000, ignore_errors=false",
            "encoding='latin-1', header=true, auto_detect=true, sample_size=20000, ignore_errors=false",
            "encoding='utf-8', header=true, all_varchar=true, ignore_errors=false",
            "encoding='latin-1', header=true, all_varchar=true, ignore_errors=true",
        ]
        last_err: Exception | None = None
        for opts in attempts:
            try:
                self.engine.execute_internal(
                    f'CREATE OR REPLACE TABLE "{table_name}" AS SELECT * FROM read_csv(?, {opts})',
                    [path_str],
                )
                return
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        raise InegiError(f"Failed to load CSV {csv_path.name} into '{table_name}': {last_err}")
