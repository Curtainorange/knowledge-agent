#!/usr/bin/env bash
export PATH="/c/Users/Curtain/.workbuddy/binaries/PortableGit/versions/1.3.0/usr/bin:/c/Users/Curtain/.workbuddy/binaries/PortableGit/versions/1.3.0/bin:/c/Users/Curtain/.workbuddy/binaries/PortableGit/versions/1.3.0/mingw64/bin:/c/Users/Curtain/.workbuddy/binaries/PortableGit/versions/1.3.0/cmd:/c/Windows/System32:/c/Windows"
export LOCALAPPDATA="C:\\Users\\Curtain\\AppData\\Local"
export TEMP="C:\\Users\\Curtain\\AppData\\Local\\Temp"
export TMP="$TEMP"
S=/c/Users/Curtain/.workbuddy/binaries/node/versions/22.22.2-6/slidep
PPTX="认知副驾半月工作汇报-2026-10-29.pptx"
cd "/d/知识学习智能体/output/认知副驾半月工作汇报-2026-10-29" || exit 1
NN="$1"
IDX="$2"
if [ -z "$IDX" ]; then
  $S upsert-dsl "$PPTX" --dsl-file "slides/${NN}.slide" 2>&1 | tail -2
else
  $S upsert-dsl "$PPTX" --dsl-file "slides/${NN}.slide" --page-index "$IDX" 2>&1 | tail -2
fi
$S lint "$PPTX" --dsl-file "slides/${NN}.slide" --page-index "${IDX:-0}" 2>&1 | tail -2
