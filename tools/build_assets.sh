#!/bin/sh
# Rebuild every game asset with Blender (headless). About 15 minutes on an M-series Mac.
#   sh tools/build_assets.sh
#   BG_PREVIEW=/tmp/previews sh tools/build_assets.sh   # also render a preview PNG of each asset
# Needs the Poly Haven sources (python3 tools/fetch_polyhaven.py, ~2 GB, CC0) and the golfer source
# sources/golfer/golfer_drive_raw.glb (AI-generated + auto-rigged; see README).
set -e
cd "$(dirname "$0")/.."
BLENDER="${BLENDER:-blender}"
run() { "$BLENDER" -b --factory-startup -P "$@" 2>&1 | grep -E "^\[|=====|Error|Traceback" || true; }
[ -d sources/polyhaven ] || python3 tools/fetch_polyhaven.py
run blender/scenery.py -- textures plants   # turf/sand/water textures, grass + reed atlases, reeds
run blender/props.py                        # ball, clubs, flagstick, cup, tee markers, furniture, cart
run blender/polyhaven.py                    # photoscanned trees/bushes/plants/rocks + impostors, ground scans
run blender/sky.py                          # HDRI sky + measured sun direction
run blender/golfer.py                       # rigged golfer with mocap swing
run blender/course.py                       # terrain, splat maps and hole data
echo "done"
