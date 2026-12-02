#!/bin/sh
# Run by the mu-python-template ONBUILD layers before the Python dependencies
# are installed. Installs the native libraries used by homr's image processing
# stack and by music21's PDF export.
#
# MuseScore is required by music21 to write MusicXML to PDF.
set -eu

apt-get update && apt-get install -y --no-install-recommends \
      build-essential \
      libgl1 \
      libglib2.0-0 \
      libgomp1 \
      libsm6 \
      libxext6 \
      libxrender1 \
      musescore3 \
      poppler-utils \
      tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

# music21 looks for `musescore` (and older versions for `mscore`).
ln -sf /usr/bin/musescore3 /usr/local/bin/musescore
ln -sf /usr/bin/musescore3 /usr/local/bin/mscore

# Scratch directory for OMR and conversion work directories.
mkdir -p /tmp/sheetmusic-work
