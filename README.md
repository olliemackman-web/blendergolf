# Blender Golf

A realistic 3-hole golf game that runs in the browser (three.js, no build step), with every
model, texture and course built procedurally in Blender by the Python scripts in `blender/`.

**Play locally:** `python3 -m http.server 8765`, then open http://localhost:8765.
**Host on GitHub Pages:** push to `main`, then Settings → Pages → Deploy from branch → `main` / root.

## Controls

**iPhone / touch** (play in landscape; in Safari use Share → Add to Home Screen for a full-screen app with offline play)

| | |
|---|---|
| Aim | Drag the view |
| Swing | On the swing pad, pull down for power, then push straight back up. Sideways drift pushes/pulls the shot; past the white line is an overswing |
| Spin | Tap the ball icon and pick the strike point: low = backspin, high = topspin, left/right = draw/fade |
| Club | ‹ › buttons |
| Top view | ⤢ button |
| Skip flyover | Tap the screen |

**Keyboard**

| | |
|---|---|
| Aim | A / D or ← / → (Shift = fine), or drag |
| Club | W / S or ↑ / ↓ |
| Swing | Space ×3: start, set power, then hit the white line for accuracy (early = slice, late = hook), or use the swing pad with the mouse |
| Top view | T |
| Help | H |

On the green the grid shows the break: dots drift downhill and turn red on steep slopes.

## Realism

- **Ball flight**: drag and Magnus lift from spin, wind that is weaker near the ground and stronger at the apex,
  spin that decays in flight. Rough and bunker lies cut spin (flyers).
- **Landing**: steep, spinning irons and wedges check up (7-iron about 3 yds of roll on a green, wedges stop or
  spin back); drivers release about 20 yds on the fairway. Greens run about stimp 10.
- **Camera**: watches the ball leave from behind the golfer, then cuts to a telephoto camera beside the landing area.
- **Look**: AgX filmic tone mapping, mowing stripes that change with the viewing direction like real turf,
  large dry/lush turf patches, and aerial haze into the distance.
- **Phones**: lower quality preset on touch devices plus dynamic resolution that drops render scale if the frame
  rate sags. `?quality=high` forces the desktop preset.

## The course

| Hole | Name | Par | Yards | Features |
|---|---|---|---|---|
| 1 | Meadow Rise | 4 | 384 | Uphill, fairway bunkers, pond left |
| 2 | Lakeside | 3 | 177 | Carry over the lake to a bunkered green |
| 3 | Long Pines | 5 | 558 | Dogleg left through pines, pond right |

## Assets (built and processed in Blender)

`sh tools/build_assets.sh` regenerates everything (Blender 4.2+; tested on 5.3). Source scans are
downloaded by `python3 tools/fetch_polyhaven.py` into `sources/` (git-ignored).

| Script | Builds |
|---|---|
| `blender/polyhaven.py` | Photoscanned trees, bushes, grass clumps, ferns, dandelions and rocks from [Poly Haven](https://polyhaven.com) (CC0): foliage cards thinned and rescaled, trunks decimated, 1K textures, plus 8-angle impostor sprites rendered in Cycles for distant trees; photoscanned sand, mud and ground textures |
| `blender/golfer.py` | The third-person golfer: AI-generated from a reference image, auto-rigged with a motion-captured golf drive (Higgsfield/Meshy), cleaned, scaled to 1.8 m and exported with the animation |
| `blender/sky.py` | Poly Haven `kloofendal_48d_partly_cloudy_puresky` HDRI: web copy plus the measured sun direction so shadows match the photographed sky |
| `blender/scenery.py` | Turf (green/fairway/rough) textures rendered from modelled grass blades, water normals, reeds |
| `blender/props.py` | Dimpled golf ball (normal map baked from a 160k-vertex sculpt), driver, iron, putter, flagstick with cloth flag, cup, tee markers, tee peg, bench, ball washer, yardage posts, bin, rake, golf bag, golf cart |
| `blender/course.py` | Hole terrain (heightfield with tee boxes, contoured greens, bunkers, ponds, cup cut in), splat maps, physics grids, tree/plant/prop placement |

Rendering: HDRI image-based lighting, sun-aligned soft shadows, GPU grass (160k blades with wind),
photoscan terrain blending, N8AO ambient occlusion, bloom, ACES tone mapping and a light grade.

## Code

- `src/physics.js`: ball flight with drag and Magnus lift, spin, bounce/roll per surface, trees, water, cup. `node tools/calibrate.mjs` prints carry distances per club.
- `src/world.js`: loads a hole; terrain shader (splat + photoscan blending, mowing stripes, putting grid), water, instanced scenery with distance LOD and impostors.
- `src/grass.js`: GPU grass blades driven by the terrain heightfield and splat map.
- `src/game.js`: flow, swing meter, third-person golfer (club fitted to the hands at address, impact timed from the mocap, procedural putting stroke), cameras, HUD, minimap, scorecard. `src/sound.js`: synthesized audio.
