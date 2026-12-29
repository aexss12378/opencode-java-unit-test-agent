#!/bin/bash
# 試跑用：雲端預設只有 Java 21，這個專案宣告 Java 17。從 Adoptium 下載並核對 SHA-256。
set -euo pipefail
home=/usr/lib/jvm/temurin-17
if [ ! -x "$home/bin/javac" ]; then
  work=$(mktemp -d)
  curl -fsS --retry 3 "https://api.adoptium.net/v3/assets/latest/17/hotspot?architecture=x64&image_type=jdk&os=linux" -o "$work/info.json"
  read -r link sum < <(python3 -I -c 'import json,sys; p=json.load(open(sys.argv[1]))[0]["binary"]["package"]; print(p["link"],p["checksum"])' "$work/info.json")
  curl -fsSL --retry 3 "$link" -o "$work/jdk.tgz"
  echo "$sum  $work/jdk.tgz" | sha256sum -c >&2
  mkdir -p "$work/jdk"
  tar xzf "$work/jdk.tgz" -C "$work/jdk" --strip-components=1
  mkdir -p "$(dirname "$home")"
  mv "$work/jdk" "$home"
fi
git -C "$CLAUDE_PROJECT_DIR" config opencode.javaHome "$home"
echo "JDK 17 已就緒：$home"
