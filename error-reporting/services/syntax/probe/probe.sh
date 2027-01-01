#!/bin/zsh
# probe.sh: tries the services of the Syntax that mini-build.sh just built ($APP) on the stand-in service beside this file.
set -e
cd "${0:A:h}"
export PATH=/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin
# A debug build holds the whole app as a library, so the probe follows the app and names none of its files.
PRODUCTS=${APP:h}
MAPS=($PRODUCTS/../../Intermediates.noindex/GeneratedModuleMaps/*.modulemap(N))
HEADERS=($PRODUCTS/../../../SourcePackages/checkouts/**/include(/N))
swiftc -swift-version 6 -parse-as-library -o probe ProbeService.swift -I $PRODUCTS -F $PRODUCTS/PackageFrameworks \
  ${=MAPS/#/-Xcc -fmodule-map-file=} ${=HEADERS/#/-Xcc -I} $APP/Contents/MacOS/Syntax.debug.dylib \
  -Xlinker -rpath -Xlinker $APP/Contents/MacOS 2> compile.txt \
  || { grep error: compile.txt | sort -u | head -20; echo "FAILED compile"; exit 0; }
npm install --silent --no-fund --no-audit --prefix codex @openai/codex@latest
mkdir -p codex-home; export CODEX_HOME=$PWD/codex-home
export PROGRAM_claude=$(whence -p claude) PROGRAM_codex=$PWD/codex/node_modules/.bin/codex
python3 StandInService.py accepted.json openrouter-models.json > requests.jsonl &
SERVER=$!; trap "kill $SERVER" EXIT
curl -s --retry 20 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:9917/openai/key
./probe
echo REQUESTS; cat requests.jsonl
