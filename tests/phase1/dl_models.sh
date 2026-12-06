#!/bin/sh
# Download pinned GGUF files listed in reports/phase1_data/model_files.json and verify sha256.
cd "D:/_mainProjects/_mimir"
python -c "import json;[print(o['repo'],o['rev'],o['file'],o['sha256']) for o in json.load(open('reports/phase1_data/model_files.json'))]" |
tr -d '\r' | while read repo rev file sha; do
  d="models/$(echo $repo | tr '/' '_')"; mkdir -p "$d"
  if [ -f "$d/$file" ] && [ "$(sha256sum "$d/$file" | cut -d' ' -f1)" = "$sha" ]; then echo "OK (cached) $file"; continue; fi
  curl -sL --retry 5 -C - -o "$d/$file" "https://huggingface.co/$repo/resolve/$rev/$file"
  got=$(sha256sum "$d/$file" | cut -d' ' -f1)
  if [ "$got" = "$sha" ]; then echo "OK $file"; else echo "HASH MISMATCH $file $got"; fi
done
echo ALL DONE
