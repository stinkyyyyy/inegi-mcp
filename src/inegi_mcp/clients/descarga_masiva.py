"""Client for INEGI's tokenless Descarga Masiva JSON catalog API."""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
from typing import Any, Literal

from inegi_mcp.http_client import InegiHttpClient

DESCARGA_API_BASE = "https://www.inegi.org.mx/app/api/descarga/descarga/descargamasiva/lista"
NAS_BASE = "https://www.inegi.org.mx/contenidos"

TAB_TINFO: dict[str, str] = {
    "all": "0",
    "microdatos": "4",
    "tabulados": "5",
    "denue": "6",
    "indicadores": "7",
    "sala_prensa": "9",
    "inv": "13",
}


def b64_encode_unicode(text: str) -> str:
    """Match INEGI's b64EncodeUnicode(text) UTF-8 Base64 encoding."""
    return base64.b64encode((text or "").encode("utf-8")).decode("ascii")


@dataclass
class DatasetFileItem:
    """Normalized downloadable file entry from INEGI Descarga Masiva."""

    id_titulo: str
    title: str
    folder_path: str
    period: str
    format: str
    size_label: str
    is_open_data_standard: bool
    download_url: str
    category: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_archivos_items(
    raw_items: list[dict[str, Any]],
    *,
    category: str,
    format_filter: str | None = None,
) -> list[DatasetFileItem]:
    results: list[DatasetFileItem] = []
    fmt_want = format_filter.strip().lower() if format_filter else None

    for item in raw_items or []:
        path_logico = (item.get("pathLogico") or "").strip()
        if not path_logico:
            continue

        titulo_full = (item.get("titulo") or "").strip()
        short_title = titulo_full.split("|")[-1] if "|" in titulo_full else titulo_full
        anio_raw = (item.get("anioInfo") or "").strip("|").replace("|", " - ")
        fmts = [f for f in (item.get("formatos") or "").split("|") if f]
        exts = [e for e in (item.get("extensiones") or "").split("|") if e]

        for fmt, ext_meta in zip(fmts, exts, strict=False):
            fmt_clean = fmt.strip().lower()
            if fmt_want and fmt_clean != fmt_want:
                continue
            parts = ext_meta.split("&")
            suffix = parts[0] if len(parts) > 0 else ""
            size_label = parts[1] if len(parts) > 1 else ""
            std_flag = parts[2] if len(parts) > 2 else ""
            if not suffix:
                continue

            results.append(
                DatasetFileItem(
                    id_titulo=str(item.get("idTitulo") or ""),
                    title=short_title,
                    folder_path=titulo_full,
                    period=anio_raw,
                    format=fmt_clean,
                    size_label=size_label,
                    is_open_data_standard=(std_flag == "CON_ESTANDAR"),
                    download_url=f"{NAS_BASE}{path_logico}{suffix}",
                    category=category,
                )
            )
    return results


class DescargaMasivaClient:
    """Walks INEGI's Descarga Masiva & Microdatos tree without scraping HTML."""

    def __init__(self, http: InegiHttpClient) -> None:
        self.http = http

    def _base_payload(
        self,
        *,
        tinfo: str,
        tipo_info: str,
        search_text: str = "",
        ag: str = "0",
        year: str = "0",
        open_data_only: bool = False,
    ) -> dict[str, str]:
        return {
            "tinfo": tinfo,
            "ag": ag,
            "prog": "0",
            "cc": "0",
            "subtema": "0",
            "anio": year or "0",
            "formato": "0",
            "datosAbiertos": "1" if open_data_only else "3",
            "textoBuscar": b64_encode_unicode(search_text.strip()),
            "ingles": "0",
            "tipoInfo": tipo_info,
        }

    async def discover(
        self,
        query: str = "",
        *,
        category: Literal[
            "all", "microdatos", "tabulados", "denue", "indicadores", "inv"
        ] = "all",
        format_filter: str | None = None,
        year: str | None = None,
        open_data_only: bool = False,
        max_depth: int = 3,
        max_results: int = 25,
    ) -> list[dict[str, Any]]:
        """Discover downloadable INEGI datasets matching a search query."""
        tinfo = TAB_TINFO.get(category, "0")
        collected: list[DatasetFileItem] = []
        seen_urls: set[str] = set()

        async def _walk_node(
            node_title: str,
            *,
            tipo_info: str,
            depth: int,
        ) -> None:
            if len(collected) >= max_results or depth > max_depth:
                return

            payload = self._base_payload(
                tinfo=tinfo,
                tipo_info=tipo_info,
                search_text=query,
                year=year or "0",
                open_data_only=open_data_only,
            )
            payload["titulo"] = b64_encode_unicode(
                node_title if node_title.endswith("|") else f"{node_title}|"
            )

            carpetas = await self.http.post_descarga_xhr(
                f"{DESCARGA_API_BASE}/obtenercarpetas", json_body=payload
            )
            if not isinstance(carpetas, list) or not carpetas:
                return

            marker = node_title if node_title.endswith("|") else f"{node_title}|"
            has_files = any((c.get("nombre") or "") == marker for c in carpetas)

            if has_files:
                archivos = await self.http.post_descarga_xhr(
                    f"{DESCARGA_API_BASE}/obtenerarchivos", json_body=payload
                )
                if isinstance(archivos, list):
                    for item in _parse_archivos_items(
                        archivos, category=category, format_filter=format_filter
                    ):
                        if item.download_url not in seen_urls:
                            seen_urls.add(item.download_url)
                            collected.append(item)
                            if len(collected) >= max_results:
                                return

            for child in carpetas:
                cname = (child.get("nombre") or "").strip()
                if not cname or cname == marker:
                    continue
                await _walk_node(cname, tipo_info=tipo_info, depth=depth + 1)
                if len(collected) >= max_results:
                    return

        if category == "denue":
            await _walk_node("Otros|DENUE", tipo_info="OTROS", depth=0)
        elif category == "inv":
            await _walk_node("Otros|INV", tipo_info="OTROS", depth=0)
        else:
            for tipo in ("PROGRAMAS", "OTROS"):
                if len(collected) >= max_results:
                    break
                list_payload = self._base_payload(
                    tinfo=tinfo,
                    tipo_info=tipo,
                    search_text=query,
                    year=year or "0",
                    open_data_only=open_data_only,
                )
                roots = await self.http.post_descarga_xhr(
                    f"{DESCARGA_API_BASE}/obtenerlistado", json_body=list_payload
                )
                if not isinstance(roots, list):
                    continue
                for root in roots:
                    rname = (root.get("nombre") or "").strip()
                    if rname:
                        await _walk_node(rname, tipo_info=tipo, depth=1)
                    if len(collected) >= max_results:
                        break

        return [item.to_dict() for item in collected[:max_results]]
