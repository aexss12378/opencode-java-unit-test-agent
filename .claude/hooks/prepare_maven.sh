#!/bin/bash
# 試跑用：Maven Central 會對雲端的共用 IP 限流（HTTP 429），改從 Google 的公開鏡像下載。
set -euo pipefail
cd "$CLAUDE_PROJECT_DIR"
mirror=https://maven-central.storage-download.googleapis.com/maven2
mkdir -p "$HOME/.m2"
if [ ! -e "$HOME/.m2/settings.xml" ]; then
  cat > "$HOME/.m2/settings.xml" <<XML
<settings>
  <mirrors>
    <mirror>
      <id>google-maven-central</id>
      <mirrorOf>central</mirrorOf>
      <url>$mirror</url>
    </mirror>
  </mirrors>
</settings>
XML
fi
# mvnw 依下載網址決定安裝位置，所以從鏡像裝好後，要放到原本網址對應的位置。
url=$(sed -n 's/^distributionUrl=//p' .mvn/wrapper/maven-wrapper.properties | tr -d '\r')
name=$(basename "$url" -bin.zip)
home="$HOME/.m2/wrapper/dists/$name/$(python3 -I -c '
import sys
h = 0
for c in sys.argv[1]:
    h = (h * 31 + ord(c)) % 4294967296
print(f"{h:x}")' "$url")"
if [ ! -x "$home/bin/mvn" ]; then
  work=$(mktemp -d)
  curl -fsSL --retry 3 "$mirror/${url#*/maven2/}" -o "$work/maven.zip"
  python3 -I -m zipfile -e "$work/maven.zip" "$work"
  chmod +x "$work/$name/bin/mvn"
  mkdir -p "$(dirname "$home")"
  rm -rf "$home"
  mv "$work/$name" "$home"
fi
./mvnw -v | head -1
