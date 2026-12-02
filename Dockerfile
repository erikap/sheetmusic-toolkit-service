FROM semtech/mu-python-template:2.0.0-beta.4

LABEL maintainer="Erika Pauwels <erika.pauwels@gmail.com>"

# PYTHONDONTWRITEBYTECODE/PYTHONUNBUFFERED are set by the template.
# MuseScore, used by music21 to write MusicXML to PDF, needs an offscreen QPA.
ENV OMR_WORK_DIR=/tmp/sheetmusic-work \
    OMR_TIMEOUT=900 \
    HOMR_DPI=300 \
    QT_QPA_PLATFORM=offscreen

USER root

# System dependencies live in on-build.sh, which the template's ONBUILD
# layers run before installing requirements.txt. See that file for details.
