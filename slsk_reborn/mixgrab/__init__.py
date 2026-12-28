"""Tracklist detection from mixgrab (https://github.com/avtii/mixgrab), copied from 0.3.3 (d4b1bd4).

mixgrab is not on PyPI, so slsk-reborn can't depend on it. tracklist.py, lookup.py and identify.py are
unchanged except that identify.py takes norm() from slsk_reborn.tracklist; to update, copy them again.
Everything specific to slsk-reborn is in slsk_reborn/mixlink.py. These modules import yt-dlp and
shazamio, which are slow to load: import them only when a link is opened.
"""
