"""Cross-host validation and script tests for the bundled skills/ pack."""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from inegi_mcp.storage.duckdb_engine import DuckDBEngine

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
EXPECTED_SKILLS = {
    "mx-site-selection",
    "mx-microdata-economist",
    "mx-osint-footprint",
    "mx-geo-viz",
}
ALLOWED_FRONTMATTER_KEYS = {"name", "description", "license", "metadata", "allowed-tools"}
FORBIDDEN_CLAUDE_VARS = (
    "$CLAUDE_SESSION_ID",
    "$CLAUDE_SKILL_DIR",
    "$CLAUDE_PLUGIN_ROOT",
    "$CLAUDE_PROJECT_DIR",
    "$ARGUMENTS",
)


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, flags=re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter fenced by ---"
    raw_yaml, body = match.groups()
    parsed: dict[str, str] = {}
    current_key: str | None = None
    for line in raw_yaml.splitlines():
        if re.match(r"^[A-Za-z0-9_-]+:", line):
            k, v = line.split(":", 1)
            current_key = k.strip()
            parsed[current_key] = v.strip()
        elif current_key and line.startswith("  "):
            parsed[current_key] = f"{parsed[current_key]} {line.strip()}".strip()
    return parsed, body


def test_skills_frontmatter_links_and_host_compat() -> None:
    found = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()}
    assert EXPECTED_SKILLS.issubset(found)

    for skill_name in EXPECTED_SKILLS:
        skill_dir = SKILLS_DIR / skill_name
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.exists(), f"Missing SKILL.md in {skill_name}"

        text = skill_md.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert len(lines) < 500, f"{skill_name}/SKILL.md exceeds 500 lines ({len(lines)})"

        fm, body = _parse_frontmatter(text)
        assert fm.get("name") == skill_name
        assert set(fm.keys()).issubset(ALLOWED_FRONTMATTER_KEYS)
        assert len(fm.get("description", "")) >= 30

        assert "## When to Activate" in body
        assert "## Workflow" in body
        assert "## Anti-Patterns" in body

        for bad_var in FORBIDDEN_CLAUDE_VARS:
            assert bad_var not in text, f"Forbidden Claude-only token {bad_var} in {skill_name}"

        for rel_target in re.findall(r"\]\((\./[^)]+)\)", body):
            resolved = (skill_dir / rel_target).resolve()
            assert resolved.exists(), f"Broken relative link {rel_target} in {skill_name}/SKILL.md"


def test_mx_geo_viz_export_geojson_and_html(tmp_path: Path) -> None:
    import importlib.util

    script_path = SKILLS_DIR / "mx-geo-viz" / "scripts" / "export_geojson.py"
    spec = importlib.util.spec_from_file_location("export_geojson", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db_path = tmp_path / "test_geo.duckdb"
    engine = DuckDBEngine(db_path)
    engine.execute_internal(
        """
        CREATE TABLE sample_denue AS
        SELECT * FROM (VALUES
            ('Café Monterrey', 'Cafeterías', '0 a 5 personas', 'Monterrey', 25.665, -100.311),
            ('Café CDMX', 'Cafeterías', '6 a 10 personas', 'Cuauhtémoc', 19.4326, -99.1332),
            ('Bad Null Island', 'Cafeterías', '0 a 5 personas', 'Nowhere', 0.0, 0.0)
        ) AS t(nom_estab, nombre_act, per_ocu, municipio, latitud, longitud)
        """
    )
    engine.close()

    # Double-check DuckDB readable before invoking exporter
    con = duckdb.connect(str(db_path), read_only=True)
    assert con.execute("SELECT count(*) FROM sample_denue").fetchone()[0] == 3
    con.close()

    out_geojson = tmp_path / "out.geojson"
    out_html = tmp_path / "out.html"
    summary = mod.export_query(
        db_path=db_path,
        sql="SELECT nom_estab, nombre_act, per_ocu, municipio, latitud, longitud FROM sample_denue",
        out_geojson=out_geojson,
        out_html=out_html,
        title="Test MX <Cafés>",
    )

    assert summary["features_exported"] == 2
    assert summary["skipped_invalid_or_oob"] == 1

    fc = json.loads(out_geojson.read_text(encoding="utf-8"))
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == 2
    assert fc["features"][0]["geometry"]["coordinates"] == [-100.311, 25.665]

    rendered_html = out_html.read_text(encoding="utf-8")
    assert "__GEOJSON_PAYLOAD__" not in rendered_html
    assert "__MAP_TITLE__" not in rendered_html
    assert "Test MX &lt;Cafés&gt;" in rendered_html
    assert "Café Monterrey" in rendered_html
