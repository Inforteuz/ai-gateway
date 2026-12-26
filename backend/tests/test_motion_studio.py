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
KIT = (ROOT / "docker" / "motion" / "studio" / "studio.js").read_text()
PAGE = f'<script type="module">import {{ studio }} from "{motion_guide.STUDIO}"; (await studio()).start()</script>'


def test_the_guide_names_only_what_the_kit_has():
    returned = KIT[KIT.rindex("return { THREE, scene"):]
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
    for name in re.findall(rf'from "{re.escape(base)}([\w.]+)"', KIT):
        assert name in docker, name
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
    assert golden["haze"] == 0.014 and golden["power"] == 12 and golden["at"] == [0.7, 0.3, 0.35]
    assert studio["haze"] == 0 and studio["indoor"] is True
    assert night["haze"] == 0.02
    assert "haze 0-0.03" in motion_guide.GUIDE
