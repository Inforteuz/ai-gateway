"""How to make a good-looking 3D video: what the motion_3d_guide tool answers (app/media_tools.py).

Chat models wrote bare three.js scenes: flat colours, ball trees, hard edges (2026-12-26, owner: "bunaqa sifatsiz
motion 3d video qilmasdan tiniq va realistic"). The renderer now has a kit with the light, materials, nature and film
grading (docker/motion/studio/studio.js); this tells the model how to use it. Since 2026-12-28 it also has ready characters that act out a script (actors.js), film cuts
and speech that moves the lips. Keep the two in step:
tests/test_motion_studio.py checks that every name used here is in the kit.
"""

STUDIO = "https://studio.local/studio.js"

GUIDE = """# 3D videos with the studio kit
render_motion_video has a built-in 3D kit at https://studio.local/studio.js: ready characters that act, nature, cinematic light, soft shadows, depth of field and film grading, recorded at 1920x1080. Do not write your own renderer, lights, sky, post-processing or animation loop, do not load three.js from a CDN, and do not build people or animals from spheres: use s.actor().

## First turn the request into a script
Read the user's words again and list, in their order: who is in it (age, clothes, colours, as told), the place, season and time of day, every event, every feeling, every line that is said. Each event becomes one action of a character and one shot that shows it. Leave nothing out and change nothing; what the user did not say, choose so that it fits. A story, a script or described events always get a narrator: write one short sentence per event in the user's language, and give the characters their own lines with `by`. Then fit it into 12 to 24 seconds.

## Example
The user: "A robot has been alone for a hundred years. In the autumn forest he meets a little fox. He kneels and holds out his hand, the fox comes, and he smiles."
render_motion_video gets `voiceover`: [{"text":"For a hundred years Bolt had been alone."},{"text":"But that day somebody was waiting for him."},{"text":"Do not be afraid, little one.","by":"Bolt","voice":"male"},{"text":"And for the first time, he smiled."}], `effects`: [{"text":"metal boot stepping on dry leaves","on":"Bolt"},{"text":"quiet autumn forest, light wind, a few birds","ambience":true}], `seconds`: 17 and this `html`:
```html
<!doctype html><html><body>
<script type="module">
import { studio, THREE } from "https://studio.local/studio.js";
const s = await studio({ look: "golden" });
s.land("forest", { path: { width: 2 } }); s.grass({ color: "#8a7a34", color2: "#c39a45" }); s.trees({ color: "#c4571b", color2: "#e6a02f" }); s.rocks(); s.motes();
const fox = s.actor("fox", { name: "Momiq", at: [1.6, -.4], face: [-3, 0] });
const bolt = s.actor("robot", { name: "Bolt", at: [-4, .3] });
const met = s.line(1, 4), says = s.line(2, 8), end = s.line(3, 12);          // the seconds at which voiceover lines 1, 2, 3 begin
bolt.play([
  { t: 0, do: "walk", to: [.35, .2], until: met + 1 }, { t: 0, do: "sad" },
  { t: met + .6, do: "look", at: fox }, { t: met + 1, do: "surprised" },
  { t: says - 1, do: "kneel", at: fox }, { t: says - .2, do: "reach", at: fox }, { t: says, do: "smile" },
  { t: end, do: "pet", at: fox }, { t: end, do: "happy" }]);
fox.play([
  { t: 0, do: "sit" }, { t: 0, do: "scared" }, { t: met, do: "look", at: bolt },
  { t: s.lineEnd(2, 10) - .6, do: "stand" }, { t: s.lineEnd(2, 10), do: "sneak", to: bolt, for: 1.8 },
  { t: end, do: "nuzzle", at: bolt }, { t: end, do: "happy" }]);
s.film([
  { t: 0, on: bolt, size: "wide" }, { t: 2, on: bolt, size: "medium", side: "left" },
  { t: met, on: fox, size: "full", move: "push" }, { t: met + 1.4, on: [bolt, fox], size: "full" },
  { t: says, on: bolt, size: "close" }, { t: s.lineEnd(2, 10), on: fox, size: "medium" },
  { t: end, on: [bolt, fox], size: "medium", move: "push" }, { t: end + 1.6, on: bolt, size: "close" }]);
s.fade();
s.start();
</script></body></html>
```

## Characters: `s.actor(kind, {name, at:[x,z], face, ...})`
- People: "man", "woman", "boy", "girl", "old man", "old woman". Options: skin, eyes, hair ("short", "long", "bun", "ponytail", "braids", "curly", "bald"), hairColor, beard (true or "long"), hat ("doppi", "scarf", "cap", "straw"), hatColor, glasses, height (metres), build (1 is slim, 1.5 stout), clothes: {top, bottom, shoes, belt: colours, style: "shirt", "dress", "robe", "coat" or "chopon", sleeves: "long" or "short"}.
- "robot": color, accent, light, height. Animals: "fox", "wolf", "dog", "cat", "rabbit", "bear", "lion", "deer", "horse", "sheep": color, under, height at the shoulder.
- `face` is where he looks at the start: [x,z], another actor or an angle (0 is toward the camera side, +z). Two people who talk stand 1 to 1.4 m apart, a person and a small animal .8 to 1.
- For other beings and machines build a Group from the shapes below; s.travel() gives it legs.

## Acting: `actor.play([{t, do, at, to, for, until}])`
`t` is the second it begins. `at` is whom or what it is done to: an actor, [x,y,z], an object or "camera". `for` is how long, `until` is the second it ends; without them it lasts as long as it should, or until the next one of its sort. Things of different sorts go on together: he walks, looks at her, talks and smiles.
- Going, with `to:[x,z]` or `to: actor` (stops in front of him) or `path:[[x,z],...]`: walk, run, trot, hop, sneak. Feet stay where they land. A person walks about 1.2 m a second and runs 3.
- Body: stand, sit, kneel, crouch, lie, sleep, bow, turn, jump, dance, tremble. Sitting is on the ground; `seat: .45` puts him on a chair or bench of that height: `at`, or where the walk before it ends, is the middle of the seat, and `face` (in sit) is where the chair looks. Give the seat's real place: he is put on the bench or chair you built there, stops in front of it before sitting, and rises to stand in front of it.
- Hands: wave, point, reach, give, pet, hug, hold, carry, drop, think, clap, cheer, shrug, cry, cover face, hands on hips, cross arms, pray, eat, write, wipe tears. `hug` with `at: actor` steps up to him by itself; give it to both.
- Head: look, nod, shake head, tilt, sniff, nuzzle, howl. Animals: bark, wag.
- Feelings stay until the next one: calm, smile, happy, laugh, love, sad, angry, surprised, scared, sleepy.
- Speech: a voiceover line with `by` equal to the actor's `name` moves his lips by itself. Do not add talk for it.
- `actor.hold(object, {hand: "right", t, until, both, offset})` puts a thing you built (a cup, a book, a flower, a letter) into his hand.
An unknown action comes back as an error with the list.

## Film: `s.film([{t, on, size, side, height, move}])`
A cut at every `t`. `on`: an actor, [actor, actor] or [x,y,z]. size: "wide" (the place), "full" (head to foot), "medium" (waist up), "close" (the face), "detail". side: "three quarter" (default), "front", "left", "right", "back", "over shoulder". height: "eye", "low", "high" or metres. move: "push", "pull", "orbit", "rise", "still". The camera finds its own place, follows whoever walks, keeps trees out of the way and moves round when a thing or a person hides the one it shows. Begin wide, show each event in its own shot of 1.5 to 4 seconds, go close for feelings and for who is speaking, show both when they touch.
- `s.line(n, other)` and `s.lineEnd(n, other)`: the second at which voiceover line n (from 0) begins and ends; `other` is used when there is no such line. The real length of the speech is known only here, so hang actions and cuts on these, not on guesses.
- `s.fade({in, out})` opens from black and closes to black. `s.seconds` is the video's length.

## Place
- `studio({look, blur, saturation, light})`: look is "day", "sunrise", "golden" (late sun), "overcast", "night", "studio" (light backdrop, products) or "dark studio" (premium products). `blur` is the depth of field (1; 0 = off). The looks are balanced: leave `light` out.
- `s.land("grass"|"forest"|"sand"|"snow"|"asphalt"|"floor", {color, color2, path:{width,color,bend}})`. The path runs along x near z=0. `s.groundY(x,z)` is the height there.
- `s.grass({count,radius,height,color,color2,flowers,flowerColors})`, `s.trees({count,near,kind:"leaf"|"pine",height,color,color2,at:[[x,z,height]]})` (a forest all round with leaves on the ground; `at` places the trees the story needs, and on "forest" land the rest grows by itself; `forest:false` for a few trees only), `s.rocks({count,radius,size})`, `s.motes({count,color,size,fall})` (dust, fireflies; `fall:.7` is snow). Autumn, spring and winter are made with the colours of the leaves and grass, and with snow.
- Houses, rooms, furniture, cars and things are yours to build, in metres, with bevelled boxes and good materials: `s.box(w,h,d,cornerRadius,mat,at,parent)`, `s.sphere(r,mat,at,parent)`, `s.capsule(r,length,mat,at,parent)`, `s.add(geometry,mat,at,parent)` for any THREE geometry. Each returns the mesh and casts a shadow. A room is a floor, two or three walls 3 to 4 m away, a window, a lamp, furniture, with look "studio" or "golden".
- Materials: `s.mat.plastic|paint|metal|rubber|cloth|skin|glass|screen|wood|stone(color, options)`, `s.mat.glow(color, power)` for lamps (power 3-6). `s.fur(mesh, {color, tip, length, density})`, `s.eye(r, irisColor, at, parent)`.

## Without a story (a product, a logo, your own creature)
- `s.shot([{t, from, look, fov}])` moves the camera smoothly without cuts; `s.focus(objectOrPoint)` inside start() sets the focus; `s.follow(walk, {from, to, look, fov})` goes along with a traveller.
- `s.travel(group, {name, path:[[x,z],...], t:[from,to], gait, legs, arms:[left,right], head, tail, height})` walks a Group you built, without legs, standing on y=0 and facing +z. gait: "walk", "run", "trot", "hop". legs: {height, gap, r, mat, joint, foot:[w,h,l], footMat, length: front to hind, which makes four legs}. Never move its legs or arms with sin(t).
- `s.start(t => { ... })`: what else moves, from t in seconds. Everything is a function of t: no `x += speed`, no Math.random(), no Date, no setTimeout. Helpers to import: `ramp(t,a,b)` is 0 before a, 1 after b; `ease(x)`; `rnd(a,b)`.
- Titles are HTML above the scene: `<div style="position:fixed;z-index:2;...">` with a Google font and a CSS animation, clear of the faces.

## Before you send it
1. Every event of the user's text has an action and a shot, in the same order, and every character looks as described.
2. Whoever acts on somebody has `at`, and stands close enough to touch when they touch.
3. The voiceover has the narrator and every spoken line; footsteps are `on` each one who walks; one `ambience` for the place; a sound for each thing that happens. Music soft or none.
4. Two or three main colours, muted natural tones, not pure #f00 or #0f0.
The page is checked before it is recorded: a picture of every shot, and the physics of every frame. Somebody outside the picture, two people inside each other, legs in a bench, a seat that is not there, a body through a wall, a thing that flies between hands or jumps: each comes back as an error that says who, when and what to change. Fix all of them and call again. Give the things you build a name (mesh.name = "bench"): the error then names them.

## Limits
Always 24 fps, at most 24 seconds and 5 characters, of them 3 with fur. A second of video takes about half a minute to draw, so a video over 7 seconds is answered at once with a link where it appears. The kit makes stylised, film-like 3D. What must look filmed with a real camera belongs to generate_video."""
