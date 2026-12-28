"""3D videos with the renderer's own kit (2026-12-26): the owner showed a flat, jagged three.js cartoon and asked for
clear and realistic ones. The kit is docker/motion/studio/studio.js, the model's instructions app/motion_guide.py."""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

from app import media_tools, motion_guide

from .test_media_tools import _messages, _offered, _reply, setup  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[2]
FOLDER = ROOT / "docker" / "motion" / "studio"
KIT = (FOLDER / "studio.js").read_text()
PAGE = f'<script type="module">import {{ studio }} from "{motion_guide.STUDIO}"; (await studio()).start()</script>'


def test_the_guide_names_only_what_the_kit_has():
    returned = KIT[KIT.rindex("return { actor: cast.actor"):]
    for name in set(re.findall(r"\bs\.([a-zA-Z]+)\(", motion_guide.GUIDE)) | {"scene", "mat"}:
        assert re.search(rf"\b{name}\b", returned), name
    materials = KIT[KIT.index("const mat = {"):KIT.index("const solid =")]
    listed = re.search(r"s\.mat\.([a-z|]+)\(color, options\)", motion_guide.GUIDE)[1].split("|")
    assert len(listed) >= 10
    for name in [*listed, "glow"]:
        assert f"    {name}: (" in materials, name
    looks = KIT[KIT.index("const LOOKS"):KIT.index("class Quad")]
    for look in re.findall(r'"([a-z ]+)"', motion_guide.GUIDE.split("look is ")[1].split("`blur`")[0]):
        assert re.search(rf'^  "?{look}"?: \{{ top', looks, re.M), look
    for kind in ("grass", "forest", "sand", "snow", "asphalt", "floor"):
        assert re.search(rf"\b{kind}: \[", KIT), kind
    for helper in ("ramp", "ease", "rnd"):
        assert f"export const {helper} =" in KIT


def test_the_kit_is_valid_javascript(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    file = tmp_path / "studio.mjs"
    file.write_text(KIT)
    done = subprocess.run([node, "--check", str(file)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr


def test_the_renderer_serves_the_kit_and_draws_it_from_its_own_copy():
    src = (ROOT / "docker" / "motion" / "render.py").read_text()
    base = re.search(r'^STUDIO_URL = "(.+)"', src, re.M)[1]
    assert motion_guide.STUDIO == base + "studio.js"
    docker = (ROOT / "docker" / "motion" / "Dockerfile").read_text()
    assert "docker/motion/studio/" in docker                 # the kit's own files, all of them
    for name in re.findall(rf'from "{re.escape(base)}([\w.]+)"', KIT):
        assert name in docker or (FOLDER / name).exists(), name
    assert "sha256sum -c" in docker
    assert not re.search(r'from "https://(?!studio\.local/)', KIT)


def test_the_guide_is_read_first_and_a_3d_page_is_kept_within_its_time(env, setup):  # noqa: F811
    seen, script, key, _ = setup
    script += [_reply(calls=[("motion_3d_guide", {})]),
               _reply(calls=[("render_motion_video", {"html": PAGE, "seconds": 25, "fps": 60})]), _reply("Tayyor.")]
    r = _messages(env, key, "3D motion video yasab ber: robot")
    assert r.status_code == 200
    assert "motion_3d_guide" in _offered(seen["bodies"][0]) and "motion_3d_guide" not in _offered(seen["bodies"][1])
    assert seen["bodies"][1]["messages"][-1]["content"] == motion_guide.GUIDE
    assert [(x["seconds"], x["fps"]) for x in seen["renders"]] == [(media_tools.MAX_3D_SECONDS, 24)]


@pytest.mark.parametrize("page", [
    '<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>',
    '<script type="module">import * as THREE from "three"</script>',
    '<script type="module">import * as T from "https://unpkg.com/three@0.160.0/build/three.module.js"</script>'])
def test_plain_three_js_is_sent_back_with_the_guide(env, setup, page):  # noqa: F811
    seen, script, key, _ = setup
    script += [_reply(calls=[("render_motion_video", {"html": page})]), _reply("Yana bir marta.")]
    _messages(env, key, "3D motion video yasab ber: robot")
    assert seen["renders"] == [] and motion_guide.GUIDE in seen["bodies"][1]["messages"][-1]["content"]


def test_a_flat_page_is_left_as_it_was(env, setup):  # noqa: F811
    seen, script, key, _ = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<h1>three steps</h1>", "seconds": 25, "fps": 30})]), _reply("ok")]
    _messages(env, key, "motion video yasab ber: uch qadam")
    assert [(x["seconds"], x["fps"]) for x in seen["renders"]] == [(25, 30)]


def test_real_looking_videos_go_to_the_video_model():
    tools = {t["function"]["name"]: t["function"] for t in media_tools.functions({"video": True, "motion": True}, {})}
    said = tools["generate_video"]["description"]
    assert "3D animated cartoons with characters" in said and "real" in said
    assert "never name films, studios, brands" in tools["generate_video"]["parameters"]["properties"]["prompt"]["description"]
    assert "motion_3d_guide" in tools["render_motion_video"]["description"]
    assert "motion_3d_guide" not in {t["function"]["name"] for t in media_tools.functions({"video": True}, {})}


def test_a_page_cannot_hide_its_own_scene_with_the_light(tmp_path):
    """A 10-second clip came out as white fog: the page asked for haze 0.3, which is per metre (2026-12-26)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    clamp = re.search(r"^export (const clamp = .+)$", KIT, re.M)[1]
    light = KIT[KIT.index("const within ="):KIT.index("export async function studio")].replace("export ", "")
    looks = KIT[KIT.index("const LOOKS"):KIT.index("class Quad")]
    file = tmp_path / "light.mjs"
    file.write_text(clamp + "\n" + looks + light + """
const out = [["day", {haze: .3}], ["overcast", {haze: 5}], ["day", {haze: 0}], ["golden", {haze: "x", power: 400, at: [0, 0, 0]}],
             ["studio", {haze: .5}], ["night", undefined]].map(([look, light]) => lightOf({look, light}));
console.log(JSON.stringify(out));""")
    done = subprocess.run([node, str(file)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    day, thick, clear, golden, studio, night = json.loads(done.stdout)
    assert 0.01 < day["haze"] < 0.02 and thick["haze"] == 0.045
    assert clear["haze"] == 0 and clear["indoor"] is False          # a clear day is still outdoors
    assert golden["haze"] == 0.014 and golden["power"] == 12 and golden["at"] == [0.7, 0.36, 0.35]
    assert studio["haze"] == 0 and studio["indoor"] is True
    assert night["haze"] == 0.02
    assert "leave `light` out" in motion_guide.GUIDE


def _node(tmp_path, code: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    (tmp_path / "gait.mjs").write_text((FOLDER / "gait.js").read_text())
    (tmp_path / "run.mjs").write_text('import { journey } from "./gait.mjs";\n' + code)
    done = subprocess.run([node, str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_feet_stay_where_they_land_and_never_go_backwards(tmp_path):
    """2026-12-26: "the robot seems to walk backwards": the legs swung with sin(t), the body slid along by itself."""
    out = _node(tmp_path, """
const out = [];
for (const [gait, feet, length] of [["walk", 2, 6], ["run", 2, 14], ["trot", 4, 8], ["hop", 4, 8], ["hop", 2, 5]]) {
  const go = journey({ length, from: 1, to: 9, leg: .45, gait, feet });
  let slip = 0, back = 0, reach = 0, sink = 0;
  for (let i = 0; i < feet; i++) for (let t = 0, was; t < 12; t += 1 / 120) {
    const f = go.foot(i, t);
    if (was) { if (was.down && f.down) slip = Math.max(slip, Math.abs(f.d - was.d)); back = Math.max(back, was.d - f.d); }
    if (f.down) reach = Math.max(reach, Math.abs(f.d - go.dist(t))); sink = Math.min(sink, f.up); was = f;
  }
  out.push({ gait, slip, back, reach, sink, start: go.dist(0), end: go.dist(12), length: go.length, landings: go.landings.length,
             times: go.landings.map((l) => l.t) });
}
console.log(JSON.stringify(out));""")
    for g in out:
        assert g["slip"] < 1e-6 and g["back"] < 1e-6 and g["sink"] >= -1e-9, g
        assert g["reach"] < 0.45, g                                # never further from the hip than the leg is long
        assert g["start"] == 0 and g["end"] == pytest.approx(g["length"], abs=0.02) and g["landings"] > 6, g


def test_too_far_for_the_time_arrives_later_instead_of_sliding(tmp_path):
    late, usual = _node(tmp_path, """
console.log(JSON.stringify([[40, 2], [3, 6]].map(([length, to]) => { const g = journey({ length, from: 0, to, leg: .45 }); return g.to; })));""")
    assert late > 4 and usual == pytest.approx(6, abs=0.6)


def test_the_shading_of_corners_is_not_commented_out():
    """A `//` in front of the closing of a one-line shader block switched ambient occlusion off in production."""
    line = next(x for x in KIT.splitlines() if "tA,vUv" in x.replace(" ", "") or "texture2D(tA" in x)
    assert "//" not in line.split("texture2D(tA")[0]
    assert re.search(r"c\*=mix\(vec3\(1\.\),mix\(vec3\(", KIT)


def test_a_path_through_snow_is_not_brown_earth():
    assert re.search(r'o\.path\.color \|\| \{ snow: "#c3cedb"', KIT)      # the first live winter clip had an orange road


def test_the_example_acts_with_the_kit_and_not_by_hand():
    example = motion_guide.GUIDE.split("```html")[1].split("```")[0]
    assert "s.actor(" in example and ".play([" in example and "s.film([" in example and "s.line(" in example
    assert "Math.sin(t" not in example and "SphereGeometry" not in example
    assert '"walk", "run", "trot", "hop"' in motion_guide.GUIDE


def _bad_picture(monkeypatch, wrong="nothing moves in the whole video"):
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response
    seen, app = [], FastAPI()

    @app.post("/render")
    async def render(request: Request):
        seen.append(await request.json())
        if not seen[-1].get("accept_picture"):
            return JSONResponse({"error": {"code": "bad_picture", "message": f"{wrong}."}}, status_code=422)
        return Response(b"\0\0\0\x18ftypmp42", media_type="video/mp4", headers={"X-Audio": "none", "X-Picture": json.dumps(wrong)})
    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://motion"))
    return seen


def test_a_broken_picture_goes_back_to_the_model_and_the_last_one_is_called_what_it_is(env, setup, monkeypatch):  # noqa: F811
    seen, script, key, _ = setup
    renders, tries = _bad_picture(monkeypatch), media_tools.MAX_USES["render_motion_video"]
    script += [_reply(calls=[("render_motion_video", {"html": f"<p>{i}</p>"})]) for i in range(tries)] + [_reply("Tayyor.")]
    assert _messages(env, key, "motion video yasab ber").status_code == 200
    told = [b["messages"][-1]["content"] for b in seen["bodies"][1:]]
    assert len(renders) == tries and [bool(r.get("accept_picture")) for r in renders] == [False] * (tries - 1) + [True]
    assert all("nothing moves in the whole video" in t for t in told)
    assert told[0].startswith("Error") and "is finished" in told[-1] and "do not call it finished or good" in told[-1]


def test_forest_land_grows_a_forest_around_a_placed_tree():
    """Prod, 2026-12-28: the page placed the one tree the fox sits under, and the "forest" had no other tree."""
    start = KIT[KIT.index("function start(frame)"):]
    assert 'ground.kind === "forest" && woods.every((w) => w.asked.at && w.asked.forest !== false)' in start[:500]
    assert 'on "forest" land the rest grows by itself' in motion_guide.GUIDE


def test_characters_are_drawn_in_every_pixel_of_the_picture():
    """2026-12-28, owner: "personajlar nega xira bunaqa tiniq emas". A heavy scene was drawn at 922x518 and blown up to
    1920x1080. Now only the land is drawn smaller; everything else has the size of the picture."""
    assert "FW = Math.max(W, Math.round(width * devicePixelRatio))" in KIT and "main = layer(FW, FH)" in KIT
    draw = KIT[KIT.index("  function draw() {"):KIT.index("  function start(frame)")]
    first, second = draw.index("camera.layers.set(LAND)"), draw.index("camera.layers.set(0)")
    assert first < second < draw.index("scene.add(under)") < draw.index("setRenderTarget(main)")
    assert "shadows.autoUpdate = true" in draw[second:]                             # the next frame has shadows again
    for thing in ("scenery(mesh)", "scenery(group)", "scenery(trunk)", "scenery(far3)", "scenery(fallen)", "scenery(f, heart)"):
        assert thing in KIT, thing
    assert "if (o.isLight) o.layers.enable(LAND)" in KIT                            # a page's own lamp lights the land too
