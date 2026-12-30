#!/bin/bash
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
HERE="$(cd "$(dirname "$0")" && pwd)"
if ! command -v python3 >/dev/null || ! command -v flac >/dev/null; then
  echo "Install Python 3 and flac first, for example with: brew install python flac"
  read -r -p "Press Return to close. " reply
  exit 1
fi
source_folder="$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "Select the extracted organ folder")')" || exit 0
parent_folder="$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "Select the parent folder for the new FLAC copy")')" || exit 0
source_folder="${source_folder%/}"
destination="${parent_folder%/}/$(basename "$source_folder") FLAC"
python3 "$HERE/convert_flac.py" "$source_folder" "$destination"
read -r -p "Press Return to close. " reply
