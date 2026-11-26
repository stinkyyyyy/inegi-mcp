"""Tests for ZIP ingestion (UTF-8 CSV, CP1252 CSV, DBF, diccionario_de_datos, zip-slip)."""

from __future__ import annotations

import io
import struct
import zipfile

import httpx
import pytest
import respx

from inegi_mcp.errors import InegiError
from inegi_mcp.storage.duckdb_engine import DuckDBEngine
from inegi_mcp.storage.ingestor import ArchiveIngestor


def _build_minimal_dbf(fields: list[tuple[str, str, int]], rows: list[list[str]]) -> bytes:
    """Create a valid minimal dBase III binary payload for dbfread testing."""
    num_records = len(rows)
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(length for _, _, length in fields)

    header = struct.pack(
        "<BBBBLHH20x",
        0x03,  # dBase III
        26,
        11,
        26,
        num_records,
        header_len,
        record_len,
    )
    field_descs = b""
    for name, ftype, length in fields:
        name_b = name.encode("ascii")[:11].ljust(11, b"\x00")
        field_descs += struct.pack("<11sc4xBB14x", name_b, ftype.encode("ascii"), length, 0)

    body = bytearray()
    for row in rows:
        body.append(0x20)  # not deleted
        for val, (_, _, length) in zip(row, fields, strict=True):
            encoded = str(val).encode("cp1252", errors="replace")[:length].ljust(length, b" ")
            body.extend(encoded)
    body.append(0x1A)  # EOF
    return header + field_descs + b"\r" + bytes(body)


@pytest.mark.asyncio
async def test_ingest_open_data_zip_with_cp1252_and_dictionary(
    engine: DuckDBEngine, ingestor: ArchiveIngestor
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        data_csv = (
            "CVEGEO,NOM_MUN,POBTOT\n"
            "19039,Monterrey,1142994\n"
            "19019,San Pedro Garza García,132169\n"
        ).encode("cp1252")
        dict_csv = (
            "NEMÓNICO,INDICADOR\n"
            "CVEGEO,Clave geoestadística única\n"
            "POBTOT,Población total\n"
        ).encode("cp1252")
        zf.writestr("conjunto_de_datos/iter_19.csv", data_csv)
        zf.writestr("diccionario_de_datos/diccionario_iter.csv", dict_csv)

    url = "https://www.inegi.org.mx/contenidos/test/iter_19.zip"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=buf.getvalue()))
        res = await ingestor.ingest_zip_url(
            url, dataset_id="test_iter_19", program="CCPV", period="2020", table_prefix="censo_19"
        )

    assert res["row_count"] == 2
    assert res["dictionary_entries_indexed"] == 2
    desc = engine.describe_table("censo_19")
    pob_col = next(c for c in desc["columns"] if c["column_name"] == "POBTOT")
    assert pob_col["description"] == "Población total"
    assert desc["sample_rows"][1]["NOM_MUN"] == "San Pedro Garza García"


@pytest.mark.asyncio
async def test_ingest_dbf_microdata_zip(
    engine: DuckDBEngine, ingestor: ArchiveIngestor
) -> None:
    dbf_bytes = _build_minimal_dbf(
        [("CVE_ENT", "C", 2), ("FAC_HOG", "N", 6), ("DELITO", "C", 12)],
        [["19", "1250", "ROBO"], ["09", "3400", "FRAUDE"]],
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("tper_vic1.dbf", dbf_bytes)

    url = "https://www.inegi.org.mx/contenidos/test/envipe_dbf.zip"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=buf.getvalue()))
        res = await ingestor.ingest_zip_url(
            url, dataset_id="test_envipe", program="ENVIPE", period="2020", table_prefix="envipe_2020"
        )

    assert res["row_count"] == 2
    assert res["tables"][0]["source_format"] == "dbf"
    rows = engine.query_internal("SELECT * FROM envipe_2020 ORDER BY CVE_ENT")
    assert rows[0]["CVE_ENT"] == "09"
    assert rows[1]["DELITO"] == "ROBO"


@pytest.mark.asyncio
async def test_ingest_blocks_zip_slip(ingestor: ArchiveIngestor) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../evil.csv", "a,b\n1,2\n")

    url = "https://www.inegi.org.mx/contenidos/test/evil.zip"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=buf.getvalue()))
        with pytest.raises(InegiError, match="Blocked unsafe ZIP member"):
            await ingestor.ingest_zip_url(url, dataset_id="evil_zip")
