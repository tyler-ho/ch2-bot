#!/bin/sh
# Build BridgeMod.swf and install it into the game's mods folder.
#
#   CH2_RESOURCES   the game's Resources folder (default: ~/ch2, a symlink; see README)
#
# The flags matter: the game runs an old AIR runtime (SWF 37), and newer AIR
# compilers emit a newer bytecode format unless float support is turned off.
# Without -compiler.float=false the game silently crashes on load.
set -e
cd "$(dirname "$0")"
CH2="${CH2_RESOURCES:-$HOME/ch2}"

amxmlc -source-path=. \
  -library-path+="$CH2/CH2Library.swc" \
  -swf-version=37 -compiler.float=false \
  -output=BridgeMod.swf BridgeMod.as

cp BridgeMod.swf "$CH2/mods/active/"
echo "installed BridgeMod.swf into $CH2/mods/active (make sure it's listed in mods.txt)"
