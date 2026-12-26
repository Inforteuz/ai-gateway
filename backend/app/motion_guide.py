"""How to make a good-looking 3D video: what the motion_3d_guide tool answers (app/media_tools.py).

Chat models wrote bare three.js scenes: flat colours, ball trees, hard edges (2026-12-26, owner: "bunaqa sifatsiz
motion 3d video qilmasdan tiniq va realistic"). The renderer now has a kit with the light, materials, nature and film
grading (docker/motion/studio/studio.js); this tells the model how to use it. Keep the two in step:
tests/test_motion_studio.py checks that every name used here is in the kit.
"""

STUDIO = "https://studio.local/studio.js"

GUIDE = """# 3D videos with the studio kit
render_motion_video has a built-in 3D kit at https://studio.local/studio.js. It gives cinematic light, sky reflections, soft shadows, ambient occlusion, depth of field, bloom and film grading, recorded at 1920x1080. Do not write your own renderer, lights, sky, tone mapping, post-processing or animation loop, and do not load three.js from a CDN: import THREE from the kit.

## Page
```html
<!doctype html><html><body>
<script type="module">
import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "golden", fov: 30 });
s.land("forest", { path: { width: 1.9 } }); s.grass({ flowers: 120 }); s.trees({ count: 34 }); s.rocks(); s.motes();

const hero = new THREE.Group(); s.scene.add(hero);              // stands on y=0, faces +z, WITHOUT legs: travel() adds them
const shell = s.mat.plastic("#eceae4"), accent = s.mat.paint("#1e8f95"), dark = s.mat.rubber("#2a2d33"), steel = s.mat.metal();
s.sphere(.25, shell, [0, .70, 0], hero).scale.set(1, 1.08, .9);  // (radius, material, [x,y,z], parent)
s.capsule(.14, .1, dark, [0, .46, 0], hero).rotation.z = Math.PI / 2;                     // hips, where the legs begin
s.capsule(.06, .1, dark, [0, .97, 0], hero);                    // neck: parts overlap, nothing floats
const head = new THREE.Group(); head.position.set(0, .98, 0); hero.add(head);
s.box(.44, .34, .36, .13, shell, [0, .16, 0], head); s.eye(.05, "#3a7bd5", [-.09, .18, .17], head); s.eye(.05, "#3a7bd5", [.09, .18, .17], head);
const arms = [1, -1].map(k => { const a = new THREE.Group(); a.position.set(k * .27, .84, 0); hero.add(a); s.sphere(.075, accent, [0, 0, 0], a); s.capsule(.045, .3, dark, [k * .02, -.2, 0], a); s.sphere(.06, accent, [k * .03, -.4, .03], a); return a; });
const walk = s.travel(hero, { name: "bolt", path: [[-3.4, .2], [0, .5], [3.6, .1]], t: [0, 9], arms, head,
  legs: { height: .44, gap: .22, r: .06, mat: dark, joint: steel, foot: [.15, .1, .25], footMat: accent } });

const pet = new THREE.Group(); s.scene.add(pet); const coat = { color: "#c9611c", tip: "#f0a35c", length: .05 };
s.fur(s.add(new THREE.SphereGeometry(.13, 48, 32).scale(1, .95, 1.55), null, [0, .25, 0], pet), coat);       // body, long along z
const face = new THREE.Group(); face.position.set(0, .4, .2); pet.add(face); s.fur(s.sphere(.105, null, [0, 0, 0], face), { ...coat, length: .035 });
s.sphere(.017, dark, [0, -.015, .14], face); s.eye(.024, "#5b3412", [-.045, .03, .1], face); s.eye(.024, "#5b3412", [.045, .03, .1], face);
const tail = new THREE.Group(); tail.position.set(0, .29, -.19); pet.add(tail); s.fur(s.add(new THREE.SphereGeometry(.06, 32, 24).scale(1, 1, 2.6), null, [0, .05, -.14], tail), coat);
s.travel(pet, { name: "momiq", path: [[-2.7, 1], [.6, 1.25], [4.2, .8]], t: [0, 9], gait: "hop", head: face, tail,
  legs: { height: .19, gap: .13, length: .24, r: .026, mat: s.mat.cloth("#4a2413") } });       // length: four legs

s.follow(walk, { from: [1.5, .75, 4.4], to: [2.3, .65, 3.6], look: [.35, .62, .3] });
s.start(t => { /* t = seconds; what else moves, from t: a turning head, a lamp, a falling leaf */ });
</script></body></html>
```

## Kit
- `studio({look, fov, exposure, blur, saturation, reach, light})`: look is "day", "sunrise", "golden" (late sun), "overcast", "night", "studio" (light backdrop, products) or "dark studio" (premium products). `blur` is the strength of the depth of field (1; 0 = off). `light` overrides the look: {sun:"#fff", at:[x,y,z], power 1-6, sky 0.5-1.3, clouds 0-1, top, horizon, haze 0-0.03 (0.01 is a clear day; more hides the hero)}. The looks are already balanced: change only what the scene needs.
- Land: `s.land("grass"|"forest"|"sand"|"snow"|"asphalt"|"floor", {color, color2, hills, path:{width,color,bend}})`. A path runs along x near z=0. `s.groundY(x,z)` is the height there. In the two studio looks use "floor" with the backdrop's colour.
- Nature: `s.grass({count,radius,height,color,color2,flowers,flowerColors})`, `s.trees({count,near,far,kind:"leaf"|"pine",height,color,color2,at:[[x,z,height]]})`, `s.rocks({count,radius,size})`, `s.motes({count,color,size,fall})` (dust, fireflies; `fall:.7` is snow).
- Shapes, all cast shadows: `s.sphere(r,mat,at,parent)`, `s.capsule(r,length,mat,at,parent)`, `s.box(w,h,d,cornerRadius,mat,at,parent)`, `s.add(geometry,mat,at,parent)` for any THREE geometry (LatheGeometry, TubeGeometry, ExtrudeGeometry with bevels, TorusGeometry). Each returns the mesh.
- Materials: `s.mat.plastic|paint|metal|rubber|cloth|skin|glass|screen|wood|stone(color, options)`, `s.mat.glow(color, power)` for lamps and lit eyes (power 3-6).
- `s.eye(r, irisColor, at, parent)` looks along +z. `s.fur(mesh, {color, tip, length, density})` grows fur on a sphere, capsule or cone.
- `s.travel(group, {name, path:[[x,z],...], t:[from,to], gait, legs, arms:[left,right], head, tail, ears:[...], height})` is the ONLY way anyone walks, runs or hops. It builds the legs, bends the knees, keeps each foot where it landed, moves and turns the body along the path, swings the arms, and leaves prints and kicked-up snow or sand. gait: "walk", "run", "trot", "hop" (`height` = metres of a jump). legs: {height: hip height, gap, r, mat, joint, foot:[w,h,l], footMat, length: front to hind, which makes four legs}. Never move that group, its arms, head, tail or ears yourself, never build legs, never swing legs with sin(t). `t` may start above 0 (he stands, then goes) and end before the end (he stops). A comfortable walk is about 0.8 m a second for legs of .45, a run or hop about 1.5 to 2.5.
- `s.follow(walk, {from, to, look, fov})`: the camera goes along with a character; the numbers are relative to him.
- `s.shot([{t, from, look, fov}])` moves the camera smoothly; the picture is in focus at `look`, so aim it at the hero. `s.focus(objectOrPoint)` inside start() overrides the focus.
- Helpers: `ramp(t,a,b)` is 0 before a, 1 after b, smooth between; `ease(x)`; `rnd(a,b)` repeats the same numbers every time.

## What makes it look good
1. Scale is metres: a character is 1 to 1.8 high, stands on y=0 and faces +z, toward the camera. fov 26-35, camera at the character's chest height, 4 to 7 away. Let the hero fill a third to a half of the picture's height.
2. Build characters from 15 to 40 overlapping rounded parts: body, belly, neck, joints, hands with fingers, ears, eyelids, mouth, buttons, seams. Joints overlap, so nothing floats. Rest things on the ground.
3. Show walking from the side or three quarters: path along x, camera beside it with follow(), the ground passing by. Someone who walks straight at the camera while it moves in seems to slide or go backwards. Arms hang in Groups placed at the shoulder. Add life: blinking every 3 seconds, a look at the other character. Start and end movements with ramp().
4. Two or three main colours, one accent. Muted natural tones, not pure #f00 or #0f0. Different materials next to each other (matt, shiny, metal).
5. Something close to the camera, the hero, and depth behind. One slow camera move, no cuts, or two at most.
6. Titles are HTML above the scene: `<div style="position:fixed;z-index:2;...">` with a Google font and a CSS animation. Keep them clear of the hero's face.
7. Everything is a function of t: no `x += speed`, no Math.random() (use rnd), no Date, no setTimeout.

8. Sound sells the picture: in render_motion_video give `effects` with footsteps `on` each character's name ("a boot pressing into fresh crunchy snow"), one `ambience` ("light winter wind in a pine forest") and a sound for each visible event.

## Checks
Before recording, the page is looked at in three places, and the finished video again. A flat, fogged or still picture, or a character outside the frame, comes back as an error that says what is wrong: fix that and call again.

## Limits
Always 24 fps. 4 to 8 seconds is best, 10 at most: a frame takes 1 to 2 seconds to draw, so 6 seconds take about 4 minutes. At most 34 trees, 20000 blades of grass, 2 or 3 furry bodies, 2 point lights without shadows. The kit makes stylised, film-like 3D. People, real animals and real places that must look filmed belong to generate_video."""
