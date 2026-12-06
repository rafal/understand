#!/bin/sh
# Links the skill, and the hooks or instructions where a harness takes them from its own
# config, into each agent's folders. Claude Code and Codex get their hooks from the plugin
# install instead.
set -eu
repo=$(cd "$(dirname "$0")" && pwd)
skill="$repo/skills/understand"
cli="$skill/scripts/understand.py"
dsh_home=${DSH_HOME:-$HOME/.dsh}
opencode_home=${XDG_CONFIG_HOME:-$HOME/.config}/opencode

link() {
  mkdir -p "$1"
  if [ -e "$1/$2" ] && [ ! -L "$1/$2" ]; then
    echo "$1/$2 exists and is not a symlink, so it was left alone" >&2
    return 0
  fi
  ln -sfn "$3" "$1/$2"
  echo "linked $1/$2 -> $3"
}

opencode_plugin() {
  major=$(opencode --version 2>/dev/null | sed -n 's/^[^0-9]*\([0-9][0-9]*\)\..*/\1/p' | head -n 1)
  case "$major" in
    0|1) echo "$repo/opencode/understand-v1.js" ;;
    *) echo "$repo/opencode/understand.js" ;;
  esac
}

antigravity_plugin() {
  python3 - "$HOME/.gemini/config/plugins/understand" "$repo" "$cli" <<'PY'
import json, sys
from pathlib import Path
target, repo, cli = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
manifest = target / "plugin.json"
if target.exists() and not (manifest.is_file() and json.loads(manifest.read_text()).get("name") == "understand"):
    print("%s exists and is not this plugin, so it was left alone" % target, file=sys.stderr)
    sys.exit(0)
(target / "skills").mkdir(parents=True, exist_ok=True)
(target / "rules").mkdir(exist_ok=True)
manifest.write_text((repo / "antigravity" / "plugin.json").read_text())
hook = str(Path(cli).with_name("hook.py"))
hooks = (repo / "antigravity" / "hooks.json").read_text().replace("__UNDERSTAND_HOOK__", json.dumps(hook)[1:-1])
(target / "hooks.json").write_text(hooks)
always_on = (repo / "instructions" / "always-on.md").read_text().replace("__UNDERSTAND_CLI__", cli)
(target / "rules" / "AGENTS.md").write_text(always_on)
skill_link = target / "skills" / "understand"
if skill_link.is_symlink():
    skill_link.unlink()
if not skill_link.exists():
    skill_link.symlink_to(repo / "skills" / "understand")
print("installed the Antigravity plugin at %s" % target)
PY
}

instructions_block() {
  python3 - "$1" "$repo" "$cli" <<'PY'
import shutil, sys
from pathlib import Path
target, repo, cli = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
begin, end = "<!-- understand: begin -->", "<!-- understand: end -->"
body = (repo / "instructions" / "always-on.md").read_text().replace("__UNDERSTAND_CLI__", cli)
block = "%s\n%s%s\n" % (begin, body, end)
text = target.read_text() if target.exists() else ""
if begin in text and end in text:
    head, rest = text.split(begin, 1)
    updated = head + block + rest.split(end, 1)[1].lstrip("\n")
elif text:
    updated = text.rstrip("\n") + "\n\n" + block
else:
    updated = block
if updated != text:
    if target.exists():
        shutil.copy(target, str(target) + ".bak")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(updated)
print("added the understand instructions to %s" % target)
PY
}

[ $# -gt 0 ] || set -- help
for target in "$@"; do
  case "$target" in
    claude) link "$HOME/.claude/skills" understand "$skill" ;;
    agents|codex) link "$HOME/.agents/skills" understand "$skill" ;;
    opencode)
      link "$opencode_home/skills" understand "$skill"
      link "$opencode_home/plugins" understand.js "$(opencode_plugin)"
      ;;
    antigravity) antigravity_plugin ;;
    dsh|deepseek)
      link "$dsh_home/skills" understand "$skill"
      instructions_block "$dsh_home/AGENTS.md"
      ;;
    bin) link "$HOME/.local/bin" understand "$cli" ;;
    *)
      echo "usage: $0 [claude] [agents|codex] [opencode] [antigravity] [dsh] [bin] ..." >&2
      exit 1
      ;;
  esac
done
