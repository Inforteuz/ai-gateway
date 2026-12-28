"""Scenes with one physical fault each, and good ones, for the check of studio/audit.js (2026-12-28).

It needs three.js and a browser, which the backend's tests have not, so it runs in the renderer's own image:
    docker run --rm -i --tmpfs /tmp:size=512m <image> python - < docker/motion/scenes.py
Exit code 1 when a fault is missed or a good scene is called wrong.
"""
import asyncio
import sys
import time

sys.path.insert(0, "/opt/motion")
import render  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

HEAD = """import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "day" }); s.land("grass"); const wood = s.mat.wood("#7a4e2c");
const A = (o={}) => s.actor("man", { name: "Ali", at: [0,0], ...o }), B = (o={}) => s.actor("woman", { name: "Vali", at: [1.5,0], ...o });
const shot = (on, size="full") => s.film([{ t:0, on, size }]);
"""
# name: (what the fault must say, the scene)
BROKEN = {
    'through_wall': ('goes through "wall"',
        'const w = s.box(.2,2,3,.01,wood,[1.5,1,0]); w.name="wall"; const a=A(); a.play([{t:0,do:"walk",to:[4,0],for:5}]); shot(a,"wide"); s.start();'),
    'stand_in_bench': ('legs of "Ali" are inside "bench"',
        'const w = s.box(1.6,.45,.5,.02,wood,[0,.225,0]); w.name="bench"; const a=A(); a.play([{t:1,do:"wave"}]); shot(a); s.start();'),
    'sit_on_air': ('sits on nothing',
        'const a=A({at:[0,0],face:0}); a.play([{t:0,do:"sit",seat:.45}]); shot(a); s.start();'),
    'in_each_other': ('inside each other',
        'const a=A(), b=B(); a.play([{t:0,do:"walk",to:[2,0],for:3}]); b.play([{t:0,do:"walk",to:[2,.05],for:3}]); shot([a,b]); s.start();'),
    'floats': ('above the ground',
        'const h=new THREE.Group(); s.scene.add(h); s.sphere(.25,wood,[0,.7,0],h); s.travel(h,{path:[[-2,0],[2,0]],t:[0,6],name:"bolt"}); s.camera.position.set(0,1,6); s.start((t)=>{ if(t>2) h.position.y+=.6; });'),
    'teleport': ('"box" jumps',
        'const a=A(); const c=s.box(.6,.6,.6,.05,wood,[-1,.3,0]); c.name="box"; shot(a,"wide"); s.start((t)=>{ c.position.x = t<3 ? -1 : 1.2; });'),
    'thing_flies': ('between their hands',
        'const a=A(), b=B({at:[3.5,0]}); const f=s.sphere(.08,wood,[0,0,0]); s.scene.remove(f); s.scene.add(f); a.hold(f,{until:3}); b.hold(f,{t:3}); shot([a,b]); s.start();'),
    'walks_out': ('outside the picture',
        'const a=A(); a.play([{t:1,do:"run",to:[9,0],for:3}]); s.camera.position.set(0,1.2,5); s.film([{t:0,on:a,size:"medium",follow:false}]); s.start();'),
    'camera_blocked': ('stands before the camera',
        'const w=s.box(6,5,.2,.01,wood,[0,2,1.2]); w.name="wall"; const a=A({face:0}); s.film([{t:0,on:a,size:"full",side:"front",clear:false}]); s.start();'),
    'flower_in_face': ('into the head of "Vali"',
        'const a=A({face:Math.PI/2}), b=B({at:[.62,0],face:-Math.PI/2}); const g=new THREE.Group(); s.scene.add(g); s.capsule(.007,.3,wood,[0,.15,0],g); s.sphere(.05,wood,[0,.33,0],g); a.hold(g); a.play([{t:0,do:"hold"}]); s.start((t)=>{ if(t>2) g.rotation.set(0,0,0); g.position.copy(b.headPos).add(new THREE.Vector3(0,-.33,0)); }); '),
}
GOOD = {
    'gives_and_hugs': """import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "day" }); s.land("grass"); s.grass({ height: .06 });
const wood = s.mat.wood("#7a4e2c"); for (const z of [-.16,-.02,.12]) s.box(1.8,.04,.12,.01,wood,[0,.45,z]); for (const y of [.62,.78]) s.box(1.8,.12,.03,.01,wood,[0,y,-.24]); for (const x of [-.8,.8]) s.box(.06,.43,.4,.02,wood,[x,.22,-.03]);
const bobo = s.actor("old man", { name: "bobo", at: [0, 0], face: 0, hat: "doppi", clothes: { style: "robe", top: "#5b7fae" } });
const laylo = s.actor("girl", { name: "laylo", at: [2.4, 6], hair: "braids", clothes: { style: "dress", top: "#e0b52c", sleeves: "short" } });
const flower = () => { const g = new THREE.Group(); s.capsule(.007,.3,s.mat.plastic("#3f7a35"),[0,.15,0],g); for (let i=0;i<6;i++) s.sphere(.032,s.mat.plastic("#e58ab0"),[.045*Math.cos(i*1.047),.32,.045*Math.sin(i*1.047)],g); s.sphere(.028,s.mat.plastic("#f0c040"),[0,.335,0],g); return g; };
const r1 = flower(); s.scene.add(r1); laylo.hold(r1, { until: 4 }); bobo.hold(r1, { t: 4 });
bobo.play([{t:0,do:"sit",seat:.45,until:7},{t:3.6,do:"take",at:laylo},{t:4.6,do:"talk",for:2},{t:8,do:"hug",at:laylo}]);
laylo.play([{t:0,do:"run",to:[.1,.8],for:2.6},{t:3,do:"give",at:bobo},{t:8,do:"hug",at:bobo}]);
s.film([{t:0,on:laylo,size:"full"},{t:2.8,on:[bobo,laylo],size:"medium",side:"right"},{t:4.6,on:bobo,size:"close",side:"three quarter"},{t:6.6,on:[bobo,laylo],size:"full"},{t:8.6,on:[bobo,laylo],size:"medium",side:"left"}]); s.start();""",
    'hug': """import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "day" }); s.land("grass"); s.grass({ flowers: 100 }); s.trees({ at: [[-4, -4, 6], [3, -5, 5.5]] });
const wood = s.mat.wood("#7a4e2c"); s.box(1.5,.05,.42,.02,wood,[0,.43,0]); for (const x of [-.6,.6]) s.box(.07,.43,.36,.02,wood,[x,.21,0]);
const bobo = s.actor("old man", { name: "bobo", at: [0, .05], face: 0, hat: "doppi", clothes: { style: "robe", top: "#5b7fae" } });
const laylo = s.actor("girl", { name: "Laylo", at: [2.6, 1.4], hair: "braids", clothes: { style: "dress", top: "#e0b72c", sleeves: "short" } });
const mum = s.actor("woman", { name: "ona", at: [-2.4, 1], face: 90 }), dad = s.actor("man", { name: "ota", at: [-1.5, 1], face: -90 });
bobo.play([{t:0,do:"sit",seat:.45},{t:3,do:"happy"},{t:4,do:"hug",at:laylo}]);
laylo.play([{t:0,do:"run",to:bobo,for:1.6},{t:2,do:"give",at:bobo},{t:4,do:"hug",at:bobo},{t:4,do:"happy"}]);
mum.play([{t:3.8,do:"hug",at:dad}]); dad.play([{t:3.9,do:"hug",at:mum}]);
s.film([{t:0,on:laylo,size:"full"},{t:2,on:laylo,size:"medium"},{t:3.6,on:[bobo,laylo],size:"medium"},{t:6,on:[bobo,laylo],size:"medium",side:"right"},{t:8,on:[mum,dad],size:"medium"}]); s.start();""",
    'boy_and_seated_grandmother': """import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "golden" }); s.land("grass", { path: { width: 1.8 } }); s.grass({ flowers: 200 }); s.trees({ count: 30 }); s.motes();
const bench = s.mat.wood("#7a4e2c"); s.box(1.5,.06,.42,.02,bench,[1.1,.45,-.5]); for (const x of [.5,1.7]) s.box(.07,.45,.36,.02,bench,[x,.22,-.5]);
const nana = s.actor("old woman", { name: "buvi", at: [1.1, -.42], face: 0, hat: "scarf", hatColor: "#b5483f", clothes: { style: "dress", top: "#4b5f86" } });
const ali = s.actor("boy", { name: "Ali", at: [-3, .3], hat: "doppi", clothes: { top: "#e8e2d4", bottom: "#2f3b52" } });
const flower = new THREE.Group(); s.scene.add(flower); s.capsule(.004,.16,s.mat.plastic("#3f7a35"),[0,0,0],flower); s.sphere(.03,s.mat.cloth("#d8455a"),[0,.1,0],flower); ali.hold(flower, { hand: "right" });
nana.play([{t:0,do:"sit",seat:.48},{t:0,do:"sad"},{t:2,do:"look",at:ali},{t:3,do:"happy"},{t:5.6,do:"hug",at:ali},{t:8,do:"laugh"}]);
ali.play([{t:0,do:"run",to:nana,for:3},{t:0,do:"happy"},{t:3.2,do:"give",at:nana},{t:5.4,do:"hug",at:nana},{t:7.6,do:"wave",at:"camera"}]);
s.film([{t:0,on:ali,size:"full",side:"left"},{t:2,on:nana,size:"medium"},{t:3.2,on:[ali,nana],size:"full"},{t:4.4,on:ali,size:"close"},{t:5.6,on:[ali,nana],size:"medium"},{t:7.6,on:[ali,nana],size:"full"}]); s.start();""",
    'seat_until': """import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "day" }); s.land("grass"); s.grass({ height: .06 });
const wood = s.mat.wood("#7a4e2c"); for (const z of [-.16,-.02,.12]) s.box(1.8,.04,.12,.01,wood,[0,.45,z]); for (const y of [.62,.78]) s.box(1.8,.12,.03,.01,wood,[0,y,-.24]); for (const x of [-.8,.8]) s.box(.06,.43,.4,.02,wood,[x,.22,-.03]);
const bobo = s.actor("old man", { name: "bobo", at: [0, 0], face: 0, hat: "doppi", clothes: { top: "#5b7fae" } });
const laylo = s.actor("girl", { name: "laylo", at: [2.4, 6], clothes: { top: "#e0b52c" } });
const rose = () => { const g = new THREE.Group(); s.capsule(.006,.2,s.mat.plastic("#3f7a35"),[0,0,0],g); s.sphere(.04,s.mat.cloth("#d8455a"),[0,.13,0],g); return g; };
const r1 = rose(), r2 = rose(); s.scene.add(r1, r2); laylo.hold(r1, { until: 4 }); bobo.hold(r2, { t: 4 });
bobo.play([{t:0,do:"sit",seat:.45,until:5.6},{t:3.6,do:"take",at:laylo},{t:6.2,do:"hug",at:laylo}]);
laylo.play([{t:0,do:"run",to:[.1,.75],for:2.6},{t:3.4,do:"give",at:bobo},{t:6.2,do:"hug",at:bobo}]);
s.film([{t:0,on:laylo,size:"full",side:"front"},{t:2.8,on:[bobo,laylo],size:"full"},{t:5.2,on:[bobo,laylo],size:"full",side:"left"},{t:7,on:[bobo,laylo],size:"medium"}]); s.start();
""",
}


async def faults(browser, script: str, seconds: float) -> tuple[list[str], float]:
    html = f'<!doctype html><html><body><script type="module">\n{script}\n</script></body></html>'
    console: list[str] = []
    context = await render._open(browser, {"html": html, "width": 640, "height": 360, "seconds": seconds, "audio": []}, 1, 0.45, console)
    try:
        page = context.pages[0]
        await page.evaluate("window.__motionSkip = true")
        await page.clock.run_for(32)
        began = time.monotonic()
        found = await page.evaluate("s => window.__studioAudit(s, 24)", seconds)
        return [f["text"] for f in found["faults"]], time.monotonic() - began
    except Exception as e:
        return [f"BROKEN PAGE {str(e)[:200]} {console[:2]}"], 0.0
    finally:
        await context.close()


async def main() -> int:
    todo = [(n, HEAD + s, w, 6.0) for n, (w, s) in BROKEN.items()] + [(n, s, None, 10.0) for n, s in GOOD.items()]
    wrong = 0
    async with async_playwright() as p:
        browser = await render._launch(p)

        async def work():
            nonlocal wrong
            while todo:
                name, script, want, seconds = todo.pop(0)
                told, took = await faults(browser, script, seconds)
                ok = any(want in t for t in told) if want else not told
                wrong += not ok
                print("ok  " if ok else "FAIL", name, f"{took:.1f}s", "" if ok and not want else told[:3], flush=True)
        await asyncio.gather(*[work() for _ in range(3)])
        await browser.close()
    print("all as expected" if not wrong else f"{wrong} not as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
