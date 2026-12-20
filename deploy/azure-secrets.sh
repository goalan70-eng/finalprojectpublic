#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
test "$(id -u)" = 0 || { echo "sudo로 실행하세요." >&2; exit 1; }
folder=/etc/akasha/private
install -d -m 0700 "$folder"
if [[ -e "$folder/entry_password" || -e "$folder/demo_key" ]]; then
  echo "기존 비밀 파일이 있습니다. 교체하려면 먼저 기존 파일을 안전하게 보관하세요." >&2
  exit 1
fi
read -r -s -p "시연 접속 암호 (16자 이상) " password
printf '\n'
read -r -s -p "접속 암호 확인 " verify
printf '\n'
if [[ "$password" != "$verify" || ${#password} -lt 16 || ${#password} -gt 256 ]]; then
  echo "접속 암호 길이 또는 입력을 확인하세요." >&2
  exit 1
fi
read -r -s -p "데모 AI 키 " key
printf '\n'
if [[ ${#key} -lt 20 || ${#key} -gt 400 || "$key" == *[[:space:]]* ]]; then
  echo "키의 길이와 공백을 확인하세요." >&2
  exit 1
fi
printf '%s' "$password" | install -o 10001 -g 10001 -m 0400 /dev/stdin "$folder/entry_password"
printf '%s' "$key" | install -o 10001 -g 10001 -m 0400 /dev/stdin "$folder/demo_key"
unset password verify key
