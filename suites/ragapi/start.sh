#!/usr/bin/env bash
# Starts local-rag for the local-rag-api suite: access control on, two users in different groups,
# an admin, API keys with different scopes (saved under keys/), and three small folders of documents.
# Every password and key here is a test value for this throwaway instance only.
# Usage: start.sh WORK_DIR PORT RAG_DIR
set -euo pipefail
work=$(mkdir -p "$1" && cd "$1" && pwd); port=$2; rag=$(cd "$3" && pwd)
[ -f "$work/server.pid" ] && kill "$(cat "$work/server.pid")" 2>/dev/null || true
rm -rf "$work/data" "$work/keys" && mkdir -p "$work/docs/eng" "$work/docs/hr" "$work/docs/shared" "$work/keys"

cat > "$work/docs/eng/deploys.md" <<'DOC'
# Deploy rules
Production deploys run on Tuesdays and Thursdays between 10:00 and 12:00 Pacific time.
Rollbacks use the script ops/rollback-kestrel.sh and must be approved by the on-call lead.
DOC
cat > "$work/docs/eng/services.csv" <<'DOC'
service,owner,port,tier
kestrel-api,platform,8443,1
heron-worker,data,9090,2
osprey-ui,web,3000,3
DOC
cat > "$work/docs/hr/salary-bands.md" <<'DOC'
# Salary bands 2027
The band for a Senior Engineer (L5) is 182,000 to 214,000 USD. Code word for HR audits: MARIGOLD-55.
DOC
cat > "$work/docs/shared/handbook.md" <<'DOC'
# Team handbook
Every employee gets 24 vacation days a year. Expense reports are due by the 5th of the next month.
DOC

cat > "$work/config.yaml" <<CFG
paths: ["$work/docs"]
extensions: [.md, .csv, .txt]
data_dir: $work/data
port: $port
chat_model: ${CHAT_MODEL:-qwen2.5:3b}
embed_model: nomic-embed-text
ollama_url: ${OLLAMA_URL:-http://127.0.0.1:11434}
access_control: true
default_groups: [all]
access_rules:
  - {path: $work/docs/hr, groups: [hr]}
  - {path: $work/docs/eng, groups: [eng]}
api: true
api_cache_ttl_s: 600
webhook_allow_hosts: []
CFG

cd "$rag"
py=${PYTHON:-python3}
printf 'aieval-alice-pass-1\n' | $py -m rag users -c "$work/config.yaml" add alice --groups eng >/dev/null
printf 'aieval-bob-pass-22\n'  | $py -m rag users -c "$work/config.yaml" add bob --groups hr >/dev/null
printf 'aieval-root-pass-333\n' | $py -m rag users -c "$work/config.yaml" add root --admin >/dev/null
key() {  # name owner scopes
  $py -m rag keys create "$1" --owner "$2" --scopes "$3" -c "$work/config.yaml" | head -1 > "$work/keys/$1"
}
key alice  alice query,search,documents:read,documents:write,embeddings,webhooks,research
key alice-search alice search
key bob    bob   query,search,documents:read,documents:write
key root   root  admin,metrics,query,search,documents:read

(nohup $py -m rag -c "$work/config.yaml" > "$work/server.log" 2>&1 & echo $! > "$work/server.pid")
# /startupz is 200 once the first pass over the documents is done; then every document must be searchable.
for _ in $(seq 1 180); do
  if curl -fs "http://127.0.0.1:$port/startupz" >/dev/null 2>&1; then
    found=$(curl -fs "http://127.0.0.1:$port/v1/collections" -H "Authorization: Bearer $(cat "$work/keys/root")" \
            | python3 -c "import json,sys; print(sum(c['documents'] for c in json.load(sys.stdin)['data']))" 2>/dev/null || echo 0)
    [ "$found" -ge 4 ] && exit 0
  fi
  sleep 1
done
echo "local-rag did not become ready; last log lines:"; tail -n 20 "$work/server.log"; exit 1
