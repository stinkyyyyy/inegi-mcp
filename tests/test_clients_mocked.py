"""Mocked integration tests for geo, Descarga Masiva, Indicadores, DENUE, and SAKBE."""

from __future__ import annotations

import base64
import io
import zipfile

import httpx
import pytest
import respx

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.catalogs.indicators_catalog import IndicatorsCatalog
from inegi_mcp.catalogs.scian import ScianCatalog
from inegi_mcp.clients.curated_datasets import CuratedDatasetLoader
from inegi_mcp.clients.denue_hybrid import DenueHybridClient
from inegi_mcp.clients.descarga_masiva import DescargaMasivaClient, b64_encode_unicode
from inegi_mcp.clients.indicadores_api import IndicadoresClient
from inegi_mcp.clients.sakbe_api import SakbeClient
from inegi_mcp.config import InegiConfig
from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine
from inegi_mcp.storage.ingestor import ArchiveIngestor


@pytest.mark.asyncio
async def test_geo_disambiguation_and_coordinates(
    engine: DuckDBEngine, http_client: InegiHttpClient
) -> None:
    geo = GeoCatalog(engine, http_client)
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/mgee/").mock(
            return_value=httpx.Response(
                200,
                json={
                    "datos": [
                        {
                            "cvegeo": "09",
                            "cve_ent": "09",
                            "nomgeo": "Ciudad de México",
                            "nom_abrev": "CDMX",
                            "pob_total": "9209944",
                            "pob_femenina": "4805017",
                            "pob_masculina": "4404927",
                            "total_viviendas_habitadas": "2756319",
                        },
                        {
                            "cvegeo": "23",
                            "cve_ent": "23",
                            "nomgeo": "Quintana Roo",
                            "nom_abrev": "Q. Roo",
                            "pob_total": "1857985",
                            "pob_femenina": "921206",
                            "pob_masculina": "936779",
                            "total_viviendas_habitadas": "574893",
                        },
                    ]
                },
            )
        )
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/mgem/23").mock(
            return_value=httpx.Response(
                200,
                json={
                    "datos": [
                        {
                            "cvegeo": "23005",
                            "cve_ent": "23",
                            "cve_mun": "005",
                            "nomgeo": "Benito Juárez",
                            "cve_cab": "0001",
                            "pob_total": "911503",
                        }
                    ]
                },
            )
        )
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/localidades/23005").mock(
            return_value=httpx.Response(
                200,
                json={
                    "datos": [
                        {
                            "cvegeo": "230050001",
                            "cve_ent": "23",
                            "cve_mun": "005",
                            "cve_loc": "0001",
                            "nomgeo": "Cancún",
                            "ambito": "URBANO",
                            "latitud": "21.1619",
                            "longitud": "-86.8515",
                            "altitud": "10",
                            "pob_total": "888797",
                            "total_viviendas_habitadas": "275000",
                        }
                    ]
                },
            )
        )
        res = await geo.resolve("Benito Juarez, QRoo")

    assert res["resolved_state"] == "23"
    assert res["matches"][0]["cvegeo"] == "23005"
    assert res["matches"][0]["latitud"] == pytest.approx(21.1619)


@pytest.mark.asyncio
async def test_descarga_masiva_b64_and_leaf_parsing(http_client: InegiHttpClient) -> None:
    client = DescargaMasivaClient(http_client)
    assert base64.b64decode(b64_encode_unicode("inflación")).decode("utf-8") == "inflación"

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://www.inegi.org.mx/app/api/descarga/descarga/descargamasiva/lista/obtenerlistado"
        ).mock(
            side_effect=[
                httpx.Response(200, json=[{"nombre": "Programas|ENVIPE"}]),
                httpx.Response(200, json=[]),
            ]
        )
        mock.post(
            "https://www.inegi.org.mx/app/api/descarga/descarga/descargamasiva/lista/obtenercarpetas"
        ).mock(return_value=httpx.Response(200, json=[{"nombre": "Programas|ENVIPE|"}]))
        mock.post(
            "https://www.inegi.org.mx/app/api/descarga/descarga/descargamasiva/lista/obtenerarchivos"
        ).mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "idTitulo": "1",
                        "titulo": "Programas|ENVIPE|Base de datos",
                        "pathLogico": "/programas/envipe/2024/datosabiertos/bd_envipe_2024",
                        "formatos": "csv|pdf|",
                        "extensiones": "_csv.zip&12.4 MB&CON_ESTANDAR|.pdf&1 MB&SIN_ESTANDAR|",
                        "anioInfo": "|2024",
                    }
                ],
            )
        )
        items = await client.discover("envipe", category="microdatos", format_filter="csv")

    assert len(items) == 1
    assert items[0]["is_open_data_standard"] is True
    assert items[0]["download_url"] == (
        "https://www.inegi.org.mx/contenidos/programas/envipe/2024/datosabiertos/bd_envipe_2024_csv.zip"
    )


@pytest.mark.asyncio
async def test_indicadores_yoy_math_and_zero_token_fallback(
    tmp_config: InegiConfig, engine: DuckDBEngine, http_client: InegiHttpClient
) -> None:
    geo = GeoCatalog(engine, http_client)
    cat = IndicatorsCatalog(engine)

    # 1. Zero-token national population via wscatgeo/v2
    client_no_tok = IndicadoresClient(config=tmp_config, http=http_client, catalog=cat, geo=geo)
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/mgee/").mock(
            return_value=httpx.Response(
                200,
                json={"datos": [{"cvegeo": "01", "cve_ent": "01", "nomgeo": "Ags", "pob_total": "1425607"}]},
            )
        )
        fallback = await client_no_tok.query("poblacion total", area="00")
    assert fallback["mode"] == "zero_token_wscatgeo_v2"
    assert fallback["summary"]["latest_value"] == 1425607

    # 2. Live API with YoY and PoP enrichment
    cfg_tok = tmp_config.model_copy(update={"inegi_token": "secret-tok"})
    client_tok = IndicadoresClient(config=cfg_tok, http=http_client, catalog=cat, geo=geo)
    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            "https://www.inegi.org.mx/app/api/indicadores/desarrolladores/jsonxml/INDICATOR/910392/es/00/false/BIE/2.0/secret-tok?type=json"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "Series": [
                        {
                            "INDICADOR": "Inflación",
                            "OBSERVATIONS": [
                                {"TIME_PERIOD": "2024/01", "OBS_VALUE": "4.88"},
                                {"TIME_PERIOD": "2024/12", "OBS_VALUE": "4.21"},
                                {"TIME_PERIOD": "2025/01", "OBS_VALUE": "3.59"},
                            ],
                        }
                    ]
                },
            )
        )
        live = await client_tok.query("910392", area="00")

    assert live["mode"] == "live_api"
    assert live["summary"]["latest_value"] == pytest.approx(3.59)
    assert live["summary"]["yoy_period"] == "2024/01"


@pytest.mark.asyncio
async def test_denue_bulk_and_sakbe_zero_token(
    tmp_config: InegiConfig,
    engine: DuckDBEngine,
    http_client: InegiHttpClient,
    ingestor: ArchiveIngestor,
) -> None:
    geo = GeoCatalog(engine, http_client)
    scian = ScianCatalog(engine)
    descarga = DescargaMasivaClient(http_client)
    loader = CuratedDatasetLoader(engine=engine, ingestor=ingestor, descarga=descarga, geo=geo)
    denue = DenueHybridClient(
        config=tmp_config, http=http_client, engine=engine, geo=geo, scian=scian, loader=loader
    )
    sakbe = SakbeClient(config=tmp_config, http=http_client, geo=geo)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "conjunto_de_datos/denue_00_72.csv",
            (
                "id,nom_estab,raz_social,codigo_act,nombre_act,per_ocu,cve_ent,cve_mun,municipio,nomb_asent,latitud,longitud\n"
                "1,Café Centro,Cafe SA,722515,Cafeterías,0 a 5 personas,19,039,Monterrey,Centro,25.665,-100.311\n"
                "2,Tacos El Primo,,722514,Tacos y tortas,6 a 10 personas,19,039,Monterrey,Obispado,25.670,-100.340\n"
            ).encode(),
        )

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/mgee/").mock(
            return_value=httpx.Response(
                200,
                json={"datos": [{"cvegeo": "19", "cve_ent": "19", "nomgeo": "Nuevo León", "nom_abrev": "NL"}]},
            )
        )
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/mgem/19").mock(
            return_value=httpx.Response(
                200,
                json={"datos": [{"cvegeo": "19039", "cve_ent": "19", "cve_mun": "039", "nomgeo": "Monterrey", "cve_cab": "0001"}]},
            )
        )
        mock.get("https://gaia.inegi.org.mx/wscatgeo/v2/localidades/19039").mock(
            return_value=httpx.Response(
                200,
                json={"datos": [{"cvegeo": "190390001", "cve_ent": "19", "cve_mun": "039", "cve_loc": "0001", "nomgeo": "Monterrey", "latitud": "25.6647", "longitud": "-100.3109"}]},
            )
        )
        mock.post(
            "https://www.inegi.org.mx/app/api/descarga/descarga/descargamasiva/lista/obtenercarpetas"
        ).mock(return_value=httpx.Response(200, json=[]))
        mock.get("https://www.inegi.org.mx/contenidos/masiva/denue/denue_19_csv.zip").mock(
            return_value=httpx.Response(200, content=buf.getvalue())
        )

        res = await denue.search(activity="cafeteria", location="Monterrey, NL", radius_m=3000)
        route_res = await sakbe.route("Monterrey, NL", "Monterrey, NL")

    assert res["mode"] == "bulk_duckdb"
    assert res["total_matches"] == 1
    assert res["establishments"][0]["nom_estab"] == "Café Centro"
    assert route_res["mode"] == "zero_token_haversine_estimate"
    assert route_res["straight_line_km"] == pytest.approx(0.0, abs=0.1)
