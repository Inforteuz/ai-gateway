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
import { studio, THREE, ramp, ease, rnd } from "https://studio.local/studio.js";
const s = await studio({ look: "golden", fov: 30 });
s.land("forest", { path: { width: 1.9 } }); s.grass({ flowers: 120 }); s.trees({ count: 34 }); s.rocks(); s.motes();

const hero = new THREE.Group(); s.scene.add(hero);
const shell = s.mat.plastic("#f1efe9"), accent = s.mat.paint("#1e9aa0"), dark = s.mat.rubber("#2a2d33");
s.sphere(.42, shell, [0, .78, 0], hero);                       // (radius, material, [x,y,z], parent)
const head = new THREE.Group(); head.position.set(0, 1.38, 0); hero.add(head);
s.sphere(.36, shell, [0, 0, 0], head).scale.set(1.1, .95, 1);
s.eye(.09, "#3a7bd5", [-.13, .04, .31], head); s.eye(.09, "#3a7bd5", [.13, .04, .31], head);
const arm = new THREE.Group(); arm.position.set(.42, .95, 0); hero.add(arm); s.capsule(.055, .26, dark, [.05, -.2, 0], arm);

const pet = new THREE.Group(); s.scene.add(pet);
s.fur(s.sphere(.3, null, [0, .36, 0], pet), { color: "#e07a1f", tip: "#ffcf8a", length: .12 });

s.shot([{ t: 0, from: [-1.5, 1.1, 6], look: [0, .9, 0] }, { t: 6, from: [1.4, 1, 4.8], look: [.2, .9, 0] }]);
s.start(t => {                                                 // t = seconds from 0; set everything from t
  hero.position.y = Math.abs(Math.sin(t * 5)) * .04;  arm.rotation.x = Math.sin(t * 5) * .5;
  head.rotation.y = Math.sin(t) * .25;  pet.position.set(.8, Math.abs(Math.sin(t * 4)) * .2, .3);
});
</script></body></html>
```

## Kit
- `studio({look, fov, exposure, blur, saturation, reach, light})`: look is "day", "sunrise", "golden" (late sun), "overcast", "night", "studio" (light backdrop, products) or "dark studio" (premium products). `blur` is the strength of the depth of field (1; 0 = off). `light` overrides the look: {sun:"#fff", at:[x,y,z], power 1-6, sky 0.5-1.3, clouds 0-1, top, horizon, haze 0-0.03 (0.01 is a clear day; more hides the hero)}. The looks are already balanced: change only what the scene needs.
- Land: `s.land("grass"|"forest"|"sand"|"snow"|"asphalt"|"floor", {color, color2, hills, path:{width,color,bend}})`. A path runs along x near z=0. `s.groundY(x,z)` is the height there. In the two studio looks use "floor" with the backdrop's colour.
- Nature: `s.grass({count,radius,height,color,color2,flowers,flowerColors})`, `s.trees({count,near,far,kind:"leaf"|"pine",height,color,color2,at:[[x,z,height]]})`, `s.rocks({count,radius,size})`, `s.motes({count,color,size,fall})` (dust, fireflies; `fall:.7` is snow).
- Shapes, all cast shadows: `s.sphere(r,mat,at,parent)`, `s.capsule(r,length,mat,at,parent)`, `s.box(w,h,d,cornerRadius,mat,at,parent)`, `s.add(geometry,mat,at,parent)` for any THREE geometry (LatheGeometry, TubeGeometry, ExtrudeGeometry with bevels, TorusGeometry). Each returns the mesh.
- Materials: `s.mat.plastic|paint|metal|rubber|cloth|skin|glass|screen|wood|stone(color, options)`, `s.mat.glow(color, power)` for lamps and lit eyes (power 3-6).
- `s.eye(r, irisColor, at, parent)` looks along +z. `s.fur(mesh, {color, tip, length, density})` grows fur on a sphere, capsule or cone.
- `s.shot([{t, from, look, fov}])` moves the camera smoothly; the picture is in focus at `look`, so aim it at the hero. `s.focus(objectOrPoint)` inside start() overrides the focus.
- Helpers: `ramp(t,a,b)` is 0 before a, 1 after b, smooth between; `ease(x)`; `rnd(a,b)` repeats the same numbers every time.

## What makes it look good
1. Scale is metres: a character is 1 to 1.8 high, stands on y=0 and faces +z, toward the camera. fov 26-35, camera at the character's chest height, 4 to 7 away. Let the hero fill a third to a half of the picture's height.
2. Build characters from 15 to 40 overlapping rounded parts: body, belly, neck, joints, hands with fingers, feet, ears, eyelids, mouth, buttons, seams. Joints overlap, so nothing floats. Rest things on the ground.
3. Limbs hang in Groups placed at the shoulder, hip or neck and turn there. Walking: legs opposite each other, arms opposite the legs, body up and down twice per cycle, a small lean, blinking every 3 seconds. Overlap movements; start and end them with ramp().
4. Two or three main colours, one accent. Muted natural tones, not pure #f00 or #0f0. Different materials next to each other (matt, shiny, metal).
5. Something close to the camera, the hero, and depth behind. One slow camera move, no cuts, or two at most.
6. Titles are HTML above the scene: `<div style="position:fixed;z-index:2;...">` with a Google font and a CSS animation. Keep them clear of the hero's face.
7. Everything is a function of t: no `x += speed`, no Math.random() (use rnd), no Date, no setTimeout.

## Limits
Always 24 fps. 4 to 8 seconds is best, 10 at most: a frame takes 1 to 2 seconds to draw, so 6 seconds take about 4 minutes. At most 34 trees, 20000 blades of grass, 2 or 3 furry bodies, 2 point lights without shadows. The kit makes stylised, film-like 3D. People, real animals and real places that must look filmed belong to generate_video."""
