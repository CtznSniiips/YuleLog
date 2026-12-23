#!/bin/bash
# Open (or update) the pull request that lists a YuleLog release in Dispatcharr/Plugins.
# Usage: registry_pr.sh X.Y.Z   (GH_TOKEN: a classic token of an account listed in the registry's plugin.json)
set -euo pipefail

VERSION="$1"
REGISTRY="${REGISTRY:-Dispatcharr/Plugins}"
REPO="${GITHUB_REPOSITORY:-CtznSniiips/YuleLog}"
BRANCH="yulelog-release"
FILE="plugins/yulelog/plugin.json"
GIT_BASE="${GIT_BASE:-https://github.com}"
SOURCE="$PWD"
RELEASE_URL="https://github.com/$REPO/releases/tag/v$VERSION"

say() { echo "$1"; echo "$1" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"; }

login=$(gh api user --jq .login)
uid=$(gh api user --jq .id)
# Returns the existing fork if there already is one, whatever it is called.
fork=$(gh api -X POST "repos/$REGISTRY/forks" --jq .full_name)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git clone -q --single-branch --branch main "$GIT_BASE/$REGISTRY.git" "$work/registry"
cd "$work/registry"

# Edit the lines in place so the diff is only what changed. The registry requires
# manifest_version to match the released plugin.json; the minimum version should too.
result=$(python3 - "$FILE" "$SOURCE/src/plugin.json" "$VERSION" <<'PY'
import json, re, sys
path, source, version = sys.argv[1:]
text = open(path, encoding="utf-8").read()
old, new = json.loads(text), json.load(open(source, encoding="utf-8"))
def key(v): return tuple(int(p) for p in v.split("-")[0].split("."))
if key(old["version"]) >= key(version):
    print("have", old["version"]); sys.exit()
want = {"version": version}
for name in ("manifest_version", "min_dispatcharr_version"):
    if name in old and name in new:
        want[name] = new[name]
for name, value in want.items():
    text = re.sub(r'(^\s*"%s"\s*:\s*)("[^"]*"|\d+)' % name,
                  lambda m: m.group(1) + json.dumps(value), text, count=1, flags=re.M)
got = json.loads(text)
if any(got[n] != v for n, v in want.items()):
    sys.exit("could not update " + path)
open(path, "w", encoding="utf-8").write(text)
print("from", old["version"])
PY
)
if [ "${result%% *}" = "have" ]; then
  say "The plugin registry already has ${result#* }, so no pull request is needed."
  exit 0
fi

# The registry downloads the zip while checking the pull request.
url=$(python3 -c "import json,sys; print(json.load(open('$FILE'))['source_url'].replace('{version}', sys.argv[1]))" "$VERSION")
curl -fsSL --retry 5 --retry-delay 3 --retry-all-errors -o /dev/null "$url" \
  || { echo "::error::$url can't be downloaded"; exit 1; }

title="[yulelog]: Bump YuleLog plugin version to $VERSION"
{
  echo "## About this submission"
  echo
  echo "Updates YuleLog $result to $VERSION."
  echo
  echo "Release notes and zip: $RELEASE_URL"
  if [ -s "$SOURCE/notes.md" ]; then echo; echo "### What changed"; echo; cat "$SOURCE/notes.md"; fi
  echo
  echo "Opened by YuleLog's release workflow, which is started by hand for each release."
} > "$work/body.md"

git config user.name "$login"
git config user.email "$uid+$login@users.noreply.github.com"
git checkout -q -b "$BRANCH"
git commit -q -m "$title" -- "$FILE"
[ "$GIT_BASE" = "https://github.com" ] && gh auth setup-git
git push -q --force "$GIT_BASE/$fork.git" "HEAD:refs/heads/$BRANCH"

# Reuse a YuleLog pull request that is still waiting instead of opening a second one.
# Plain API calls, because "gh pr edit" asks for more token scopes than this needs.
open=$(gh api "repos/$REGISTRY/pulls?state=open&head=$login:$BRANCH" --jq '.[0].number // empty')
if [ -n "$open" ]; then
  link=$(gh api -X PATCH "repos/$REGISTRY/pulls/$open" -f title="$title" -F body=@"$work/body.md" --jq .html_url)
  say "Updated the plugin registry pull request: $link"
else
  link=$(gh api -X POST "repos/$REGISTRY/pulls" -f title="$title" -f head="$login:$BRANCH" -f base=main \
    -F body=@"$work/body.md" --jq .html_url)
  say "Opened the plugin registry pull request: $link"
fi
