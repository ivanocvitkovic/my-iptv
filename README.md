# My IPTV

[Open the M3U in TiviMate](https://raw.githubusercontent.com/ivanocvitkovic/my-iptv/main/playlist.m3u).
In TiviMate select **Add playlist → M3U playlist** and enter that URL.
The M3U includes the Broadcast Atlas XMLTV guide for channels with a matching guide ID.

GitHub Actions validates daily at 04:00 UTC, on changes to the inputs, or on demand.
The generator uses the [Broadcast Atlas broadcaster-published catalog](https://broadcastatlas.com/official)
and documented first-party URLs in `official-supplement.m3u`. Catalog inclusion is not a
license to retransmit a channel; this project indexes publicly offered direct streams
and does not rehost the video or bypass access restrictions.

Optional `custom.m3u` entries use standard `#EXTINF` followed by a public, authorized
HTTP(S) stream URL. Keep credentials and time-limited links out of this public repository.
Custom entries go through the same checks; the workflow does not edit the file.
For verified English-language Canadian custom channels, set `group-title="Canada"`.

`validation-report.json` counts unique channels and category memberships by decoded
resolution. `validated-streams.json` records the tested URLs and codecs, and
`rejected-streams.json` lists excluded candidates and why. An empty result or a sharp
drop from the last validated build will not replace the playlist. Failed runs retain
their available reports as Actions artifacts. Runner playback is not a guarantee
of availability from another country or at a later time. Some players or streams may
have regional restrictions, and links that require authentication or DRM are excluded.
