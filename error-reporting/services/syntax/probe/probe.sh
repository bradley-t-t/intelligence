#!/bin/zsh
# probe.sh <Syntax checkout>: compiles the app's own services and tries them on the stand-in service beside this file.
set -e
cd "${0:A:h}"; A=$1/app
export PATH=/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin
sed '/^extension FileExcerpt/,$d' $A/models/assistants/FileExcerpt.swift > FileExcerptPart.swift
swiftc -swift-version 6 -parse-as-library -o probe ProbeService.swift FileExcerptPart.swift $A/constants/assistants/*.swift \
  $(ls $A/models/assistants/*.swift | grep -vE "ChatConversation|AssistantPanel|ChatMessage|FileExcerpt") \
  $(ls $A/services/assistants/*.swift | grep -v ConnectionService) $A/utils/assistants/AssistantPromptUtility.swift 2> compile.txt \
  || { grep error: compile.txt | sort -u | head -20; echo "FAILED compile"; exit 0; }
npm install --silent --no-fund --no-audit --prefix codex @openai/codex@latest
mkdir -p codex-home; export CODEX_HOME=$PWD/codex-home
export PROGRAM_claude=$(whence -p claude) PROGRAM_codex=$PWD/codex/node_modules/.bin/codex
python3 StandInService.py accepted.json openrouter-models.json > requests.jsonl &
SERVER=$!; trap "kill $SERVER" EXIT
curl -s --retry 20 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:9917/openai/key
./probe
echo REQUESTS; cat requests.jsonl
