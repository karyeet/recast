# Recast

Run `py server.py` on Windows or `python3 server.py` on Linux, then open [the game](http://127.0.0.1:8765/). On Windows you can also double-click `start.cmd`. Leave the server running while playing.

The HTTP server needs Python 3.11+ and recent FFmpeg and FFprobe executables on PATH with H.264, AAC, Opus and WebM support. The browser needs microphone access and MediaRecorder. Edge was tested on Windows.

## Docker on Debian WSL

The Dockerfile targets Linux x86-64 and uses a CPU build of whisper.cpp. You need Docker Engine with Compose v2. No host installation of the media, speech or Steam tools is required. Use the Debian filesystem for the database. Running Windows SQLite against a WSL network share can cause locking failures.

When ready to download and build the image, from Debian use

```sh
cd /home/ks/dub-off
docker compose up --build -d
docker compose logs -f game
```

Open [the game](http://127.0.0.1:8765/). The host port is bound to loopback. Stop the game with `docker compose down`. Run one game container because live lobbies are in memory. The game mounts `config/` read-only. The `.data/` and `.sessions/` directories need to be writable by UID and GID 1000. Stop the game before backing up `.data/`.

### Change the game name

Edit `GAME_NAME` in the project's `.env` file. The default is `Recast`. For example, set `GAME_NAME='Voice Party'` and run `docker compose up -d game` between rounds. Compose recreates the server, which closes open lobbies. Refresh your browser. No image rebuild or new artwork is needed. For a native Python launch, set the same variable in your shell before starting the server.

The home and lobby wordmarks use the bundled Luckiest Guy font. Longer multiword names wrap onto two lines on the home screen. Use up to 64 printable characters. The setting also changes page titles, the premiere download filename, and the server and catalog client names. Account data, lobby codes and the external Dub-Off catalog are independent of the game name.

### What the image includes

The build uses the Python 3.12 slim Bookworm image, Debian packages for FFmpeg, FFprobe, libarchive and the Steam runtime, [whisper.cpp b5907](https://github.com/ggml-org/whisper.cpp/releases/tag/b5907) built from a pinned commit, [sherpa-onnx 2.0.4](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.4), [Deno 2.9.9](https://github.com/denoland/deno/releases/tag/v2.9.9) and [Valve's Linux SteamCMD bootstrapper](https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz). The final stage omits the compiler and build tools.

Docker downloads [yt-dlp 2026.12.12](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12), the [Whisper model](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-large-v3-turbo-q5_0.bin) and the [TitaNet](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) and [pyannote](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-segmentation-models) models in a separate, cacheable build stage. The build verifies SHA-256 checksums for these downloads, the pyannote license, sherpa-onnx and Deno. A mismatch stops the build. The models and yt-dlp are stored in the image, with no host dependency mounts.

Only the local demo files `.tools/sample-720.mp4` and `.tools/sample-lines.json` are copied from `.tools/`. Git ignores both, so keep them for builds on another machine or transfer the built image privately. The browser profile, Windows binaries, recordings and accounts are excluded from the build context. Only distribute the image where you have permission.

### Local VoicerPacks cache

To populate or refresh the optional cache, run these commands from the project directory as the WSL project owner with Docker access.

```sh
mkdir -p -m 700 .data/voicerpacks
docker compose --profile voicerpacks run --rm --build voicerpacks
```

The worker checks hosted dub packs under 100 MB one at a time, skips already verified versions and pauses on rate limiting. For an interrupted initial download, use `docker compose --profile voicerpacks run --rm voicerpacks python vp_cache.py --resume` to skip previously saved listings. It saves the ZIP and script counts under .data/voicerpacks, alongside the game's other persistent data. No downloaded content runs as code. The game uses the stored version until the next manual sync. Refresh the browser after syncing. Search results can take five minutes to refresh. Old ZIP versions remain on disk after an update.

### Verification

Use `docker compose --profile test run --rm --build tests` when ready to build and test. The test container has no external network or account mounts. It exercises the speech tools on the first 15 seconds of the bundled demo and simulates Workshop downloads. Building the image itself requires network access.

For a live Workshop check, use **Find clips**, paste a Workshop item URL and add it to the vote, then vote for it. Verify that the clip reaches the lobby or that Steam reports a download error and the folder option remains available. Automatic imports can contact Steam and GGNetwork. Only clicking **Open ManifestDeX** opens the external download page.

## Prepare a clip

Open **Clip editor** from the main menu or visit **/editor** directly. No name, account or lobby is required. Your draft belongs to the current browser and sign-in. It expires after two hours of inactivity or a server restart.

1. Upload a local video (up to 20 GiB), paste a YouTube link, open a pack or try the demo. Video imports default to the full video at up to 720p. Choose 360p for a smaller file or trim the video. The entire source file is uploaded for local videos. The editor shows elapsed time and progress for each YouTube import step, including downloaded megabytes when the total size is unknown.
2. Check the cast and dialogue. Add roles and lines manually or use **Detect lines** to replace the script. Speaker identification and transcription run together and report progress separately. A moving bar means the current step has yet to report a percentage. Play each cue and click its text to adjust the speaker, timing and dialogue. Times are relative to your selection.
3. Give each role at least one line and select **Export ZIP**. The pack includes the processed video, script and any backing track and portraits. The pack limit is 1 GiB. Use **Open pack** to edit it again.

## Try a round

1. Create a lobby and use the lobby code button to invite friends. For a local test, open the link in a separate tab and pick a different name. New lobbies start with up to four random suggestions from cached Dub-Off scenes and VoicerPacks. Multi-role clips with dialogue get priority. The host can remove suggestions. Invite everyone before casting the last vote. A solo vote locks in immediately.
2. Everyone can use **Find clips** and **Add to vote** to shortlist up to 24 catalog packs together. The host can also upload a prepared pack to add a local clip or replace the previous one. Adding a clip leaves your vote open. Vote for one clip and switch freely until everyone has voted. The most votes wins. The host breaks a tie between leaders. If a player disconnects, the host can remove them to finish voting.
3. The server imports the winner. The host chooses a clip inside a winning multi-clip pack, can retry failed imports, and can reopen voting before recording. Reopening clears votes and releases claimed roles. Up to 12 players can claim up to 64 roles. Each role has one owner. Players without roles can watch the premiere.

   Claim roles directly or choose **Vote for random roles**. You can undo your vote until more than half the lobby votes yes. The server then shuffles every role, including claimed roles. It assigns the longest scripts first, giving the next role to the player with the fewest lines. Ties are randomized. A role always stays with one player. Everyone gets a turn before anyone gets a second role. If there are fewer roles than players, some players join the audience. Votes reset after each shuffle and players can still release and claim roles before the host starts recording. Kept takes prevent further shuffles that round.
4. Start dubbing. The top of the studio shows how many lines each player has kept, including while you wait for others to finish. **Original** or Space plays the current line. **Record** or R starts a countdown. Turn on Guide to hear the original during recording and use headphones. **My take** previews the take. **Keep take** submits it and advances. Before keeping, you can retake as often as you like. Skipped lines remain in **Your lines**. Each kept take is final for that round. Keep the recording tab in the foreground. If a player leaves or is removed, anyone who has finished their own lines can use **Take over** on an open role. Kept lines stay in the mix and other recordings continue.
5. Everyone clicks **Ready to watch**. The readiness bar counts players. The shared premiere starts two seconds after the last player is ready. A playback bar shows elapsed and total time. Each browser adjusts its playback rate for small timing differences and seeks to catch up after larger delays. Replays use a fresh ready check. **New round** keeps the group together and offers the previous clip alongside up to four new suggestions. The host can remove someone who disconnected. If the host goes offline another player can take over after 20 seconds.

Both file and YouTube imports are converted to H.264 MP4 on the server. Everyone in the lobby can use **Download MP4** once mixing finishes. The original dialogue is replaced by the kept takes. A separate backing track, when provided, preserves music and effects. The game never upscales a low-resolution source.

## Dub-Off scene API

Send a JSON POST with the `X-Dub: 1` header. The server accepts scene IDs and never follows source credits. The index excludes Choicer Voicer and GameBanana based on both attribution and links, including embedded links in the credits of Dub-Off Editor scenes.

| Endpoint | Example JSON body | Result |
| --- | --- | --- |
| `/api/catalog/search` | `{"source":"duboff","query":"titanic","page":1}` | Up to 15 results, source URLs and pagination |
| `/api/catalog/info` | `{"source":"duboff","id":"you-turned-her-against-me"}` | Cast, timestamps in milliseconds, original credit and cache status |
| `/api/catalog/scene-status` | `{}` | Completed scene count, total and storage limit in bytes |
| `/api/<room>/pack` | `{"source":"duboff","id":"you-turned-her-against-me","rev":0}` | Import into an idle lobby using the current revision and host's `X-Player` header |

The game and download worker share `.data/scenes/`. Unfinished scenes stay in `pending/`. Completed folders in `packs/` contain a playable MP4, a manifest, original audio and any supplied backing, vocals and character images. The game can import a scene ahead of the queue. The worker uses a decimal 200 GB cache ceiling, reserves room for metadata and leaves at least 1 GiB free. The index includes publicly listed community submissions that may still be unreviewed.

To refresh the catalog and download missing scenes, run the following from the project directory with Docker Compose. The optional worker exits after one pass and shares only the scene cache. Its progress and any errors are saved in `.data/scenes/progress.json`. Use the second command to resume from the saved index instead of refreshing it.

```sh
mkdir -p .data/scenes
docker compose --profile scenes run --rm --build scenes
docker compose --profile scenes run --rm scenes python duboff.py --resume
```

## Community clips

Open **Find clips** from home or the lobby. Search [Dub-Off](https://app.dub-off.com/solo/scenes), [Choicer Voicer](https://choicervoicer.com/packs/), [VoicerPacks](https://voicerpacks.com/packs?type=dub&origin=hosted), [GameBanana](https://gamebanana.com/mods/games/20674) and [Dub Night Live](https://steamcommunity.com/app/5099290/workshop/) together, filter by source, or paste an individual mod or Workshop item URL. Results come from public listings and may change or become unavailable. The host can replace the lobby clip and script. Guests can browse and share links.

- **Catalog size limit** shows external packs below 100 MB (100,000,000 bytes). The browser checks Choicer Voicer archive headers, each GameBanana file and Workshop file metadata. Unknown sizes are hidden. All locally stored Dub-Off scenes remain available, and the separate upload limits still apply.
- **Sort by** orders clips by the fewest or most roles or lines. Set minimums, maximums or both. Equal bounds select an exact count. **Reset filters** clears the count ranges and restores the default order while keeping the search and source. The controls include all matching local Dub-Off scenes and VoicerPacks, plus results from external sources as pages load. Missing counts sort last and cannot satisfy a range. A multi-scene pack can match when a scene fits both ranges. New script metadata updates results automatically.
- **Role and line counts** come from the clip's own listing, timed script or imported files. A dash means the count is unavailable. Packs with multiple clips show counts per clip, with ranges where the clips differ. Workshop ZIP counts identified by their own origin file stay in the importing browser.
- **Metadata lookup** reads only the ZIP directory and script entries for visible GameBanana and Choicer Voicer results using HTTP byte ranges. Cached counts update the cards automatically. Multi-file submissions show counts by version in the picker. A dash remains when byte ranges or the archive format are unsupported. Previously cached packs stay available. Full archives are requested only when importing a pack.
- **Dub-Off** shows built-in and public community scenes from the saved index. Search by scene, film, character or contributor, or paste a scene URL. Winning the vote imports the video, original reference, timed lines and available portraits. Only the separate backing is mixed with player takes. The source filter shows download progress.
- **Dub Party search** is off by default. In `config/catalog.json`, set `dubPartySearch` to `true` to enable it or `false` to turn it off. Reopen **Find clips** or refresh the page. The server reads this setting on each search without a Docker rebuild or restart. Missing or invalid settings keep Dub Party off.
- **Browsing** loads more clips as you scroll. Use **Load more** to advance manually or **Back to top** to change filters. Returning to Find clips in the same tab restores your position. The browser reuses up to 32 successful listing pages for two minutes. The server caches up to 180 source pages in five-minute windows. These caches contain public listings only.
- **Choicer Voicer** searches dub, voice and compilation packs by title, creator and keywords. Paste a link from `https://choicervoicer.com/packs/` or choose the source in **Find clips**. The winning archive is imported into the lobby. Multi-clip packs show a clip picker. The server caches the public index for 15 minutes and only imports known pack IDs from the configured archive host.
- **VoicerPacks** lists directly hosted, validated dub packs. Search or paste a link like `https://voicerpacks.com/packs/the-muffin-man`. The server excludes external links and packs whose rounded sizes could reach 100 MB. Search uses the public index and reads cached script counts for saved packs. If the index is unreachable it searches the local cache. The server verifies the local ZIP checksum and imports that version. Uncached packs use their own listings for counts until import. ZIPs are always checked again during import.
- **GameBanana** offers a choice of supported pack versions. Pick **Choose file** and add the desired version to the vote.
- **Dub Night Live** is the only searchable Workshop by default. Direct Dub Party links and ZIP imports still work. The server starts the download when the Workshop item wins. Steam Workshop, GGNetwork and ManifestDeX item links can also identify a pack. Only the two configured game IDs are supported. The host can choose one clip if an archive contains several.
- **Automatic import** checks the server's Steam library and public Steam file URL first. If neither is available, the server sends the public Workshop URL to GGNetwork. Steam metadata and GGNetwork lookups use a four-second socket timeout each. If neither source has a file, the game immediately offers manual import. The automatic path skips SteamCMD because anonymous downloads have failed for both games. Each import still requires Steam metadata validation. Unsafe links and failed pack checks stop the import. Downloaded archives are checked before the lobby clip changes.
- **Manual fallback** appears after a failed Workshop import. **Open ManifestDeX** opens the selected item in a new tab. Complete any verification, download the full ZIP and return to **Upload ZIP**. The archive is scanned before the lobby changes. You can also use **Import folder** in Find clips.
- **SteamCMD** remains available for explicit requests with `provider="steam"`. The player-facing voting flow does not start it.
- **Import folder** uploads a complete item folder, typically `steamapps/workshop/content/<app ID>/<item ID>`. Use this when the server is on a different machine. For automatic detection on the server, set `DUB_STEAM_LIBRARIES` to Steam library roots containing `steamapps`, separated by semicolons on Windows or colons on Linux. Only configure libraries whose Workshop files you want hosts to access.

The importer accepts ZIP archives, folders and, with compatible libarchive support, 7z and RAR archives. The importer ignores programs, extensionless placeholders, nested archives and unrelated files. It checks paths and size limits even for skipped files. ZIP entries outside the allowlist are never opened. Suspicious media signatures, unsafe paths, links and encrypted entries are rejected. Selected data is written under generated private filenames without archive permissions. Pack content is never used as a command. Upload and catalog downloads are limited to 1 GiB, with a 2 GiB expanded limit and 4,096 entries. The original archive is discarded. Checked files for a pending selection expire after ten minutes. Only converted media and parsed script data are used in a round. These checks are not an antivirus or a sandbox. Use trusted sources.

Workshop packs with a matching `clip.json` supply the title, cast and timed cues, including millisecond timestamps and sound effects. The game shows re-encoded PNG portraits, plays the original video for reference and mixes voices with the declared backing audio. Room audio is a fallback when no backing track is present. Metadata references resolve only to validated pack entries.

Video packs can supply timed character lines through Choicer Voicer .ini or .txt files paired with the voice recordings, or through JSON dialogue with start and end times in seconds. The host can scrub and pause the preview. For silent videos the game builds the preview from the backing and timed voice recordings. Those guide voices stay out of the finished dub. A separate recognized backing track is mixed under the new voices. Voice-only packs use a matching image or a plain background. If the script is missing or incomplete, open the pack in the standalone **Clip editor** and use **Detect lines** or enter the roles and lines manually. Proprietary game assets and unsupported pack formats cannot be imported.

## Accounts and history

Choose **Sign in** and **Create an account** to register on this server. Choose a unique username with 3–24 letters, digits, underscores or hyphens and a password of 8 to 256 characters. Registration checks a small local list of predictable passwords. Your lobby display name starts with a random suggestion. Edit it or select **Shuffle name** on the main menu or in **Find clips**. Both fields use the same name. Guests keep it in local storage. Signed-in players save it to their account across devices. Signing out restores the guest name on that browser. Changing your display name leaves your sign-in username unchanged. The server hashes passwords with scrypt (N=131072, r=8, p=1) using a fresh random 16-byte salt. Only the salt and 64-byte digest are stored with the account. The browser submits the password in a POST body and clears the field. No password is saved to web storage or included in an application log. Keep passwords unique and use a password manager.

Session cookies are HttpOnly and SameSite=Strict. The server stores only a digest of each random token. A successful sign-in replaces the previous session on that browser. Sessions expire after 30 days or on sign-out, with at most eight active sessions per account. There are separate per-address and per-username attempt limits. These limits are held in memory and reset on restart. There is no email or password recovery service.

Sign in before keeping a take to save it. **Profile** shows totals for saved videos, kept takes, distinct roles per round and recorded time. Removing history entries updates the totals. Search by title, role, player or line and filter the results. **Group videos** includes completed videos for rounds you contributed to or attended at mix time. Cast credits use lobby display names and roles. **My takes** holds your individual WAVs. Play, download or remove items from the page. Removing your video entry leaves other players' copies available. Deleting a take does not change an existing mix. Discarded retakes stay in the browser. Guest takes contribute to the shared video but have no individual account history.

The server keeps credentials, sessions and library membership in `.data/accounts.sqlite3`, with private audio and video files alongside it. Back up the entire `.data/` directory with the game stopped. Mount it on persistent storage when deploying. Keep this directory private. Saved items have no automatic expiry, so monitor free disk space.

### Server archive

The existing account with the username `karyeet` can open **Profile** and select **Admin · All dubs**. The server checks the signed-in account for every search and media request. The name is reserved against public registration. A server without this account has no admin access. An account on one server has no privileges on another server.

The archive lists each saved group video once and includes individual takes saved to accounts. Account library deletion rules still apply. Completed guest-only videos are saved in `.data/` without a personal library entry and have no automatic expiry. Individual guest takes remain temporary. Monitor free space and restrict access to the data directory and backups.

### Microphone and recording

Open **Test microphone** on the home screen or **Mic settings** in the studio to choose an input and adjust automatic gain, noise suppression and echo cancellation. All three start enabled where supported. The input volume slider ranges from 0% to 200% with 100% as the default. The violet waveform shows the original line. A cyan overlay shows microphone activity during recording and remains available when reviewing the take. The two layers share a time axis and use separate level scales. Changes update the local meter immediately and apply to future takes in this browser. Some microphones or browsers control individual effects themselves.

## Speech tools

The Docker image includes the Linux tools and models. The instructions below are for running outside Docker. The game uses [whisper.cpp](https://github.com/ggml-org/whisper.cpp) with the quantized [Whisper large-v3-turbo model](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-large-v3-turbo-q5_0.bin) for timed words. [sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/speaker-diarization/models.html) runs pyannote speech segmentation and NeMo TitaNet speaker clustering in parallel with transcription. This estimates which lines share a speaker. It cannot infer character names reliably. Crosstalk, music, stylized voices and short interjections may need correction.

For a non-Docker server, install the platform-specific `whisper-cli` and `sherpa-onnx-offline-speaker-diarization` binaries on PATH. Copy these files from this workspace, preserving their paths.

- `.tools/whisper.bin`
- `.tools/speaker.onnx`
- `.tools/sherpa-onnx-pyannote-segmentation-3-0/model.onnx` and its license
- Optional local demo video and its timing data in `.tools/sample-720.mp4` and `.tools/sample-lines.json` if you have permission to use them

For YouTube imports, install [yt-dlp](https://github.com/yt-dlp/yt-dlp) and Deno on PATH. Imports require outbound internet access and a downloadable public video. Use media you have permission to download and share. If an import fails, upload an authorized file. Longer movies can take substantial time, memory and disk space to process. Allow room for the source file, conversion, temporary audio, recordings and final MP4.

## Hosting for friends

Local development uses HTTP on loopback. Compose publishes the game port on 127.0.0.1 only. For a domain, set **DUB_PUBLIC_ORIGIN** to your exact HTTPS origin, with no path, in the environment used by Docker Compose. Recreate the game service when changing this value. The default accepts local addresses only and rejects forwarded requests.

    DUB_PUBLIC_ORIGIN=https://dub.example.com docker compose up -d game

Run one process behind an HTTPS reverse proxy on your server and join via your domain. Keep port 8765 inaccessible to external clients. Only the proxy should be able to reach the backend. Preserve the public Host, overwrite X-Forwarded-Proto with the actual scheme and set X-Forwarded-For to the client IP. The application uses the rightmost forwarded address for rate limiting in domain mode. The proxy must enforce HTTPS and reject incorrect hosts. Public mode requires HTTPS forwarding and uses Secure cookies with the __Host- prefix. It also sends HSTS for one year. Disable request body, cookie and X-Player header logging in the proxy and any monitoring tools. Microphone access on remote devices requires a secure context. Set the proxy upload limit and timeouts to accommodate your chosen clip sizes. Forward all paths to the same process. A minimal Caddy site block for a private deployment looks like this.

```
dub.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

Use a dedicated unprivileged account with write access to `.sessions/`, `.data/` and the model cache. Preserve the original Host header and use HTTPS for the domain. Restrict access to your group at the proxy. Guest uploads are supported. The game bounds concurrent uploads, pack imports, catalog searches and encoders. Docker runs the game without root or Linux capabilities and disables core dumps. The app, public files and speech tools are read-only to the game user. SteamCMD retains its own writable update directory. There is no per-user storage quota or separate sandbox for media processors. Keep the service private, limit traffic at the proxy, monitor storage and rebuild regularly with patched dependencies. Do not expose the project directory as static files. Only `public/` is meant for browser access.

Rooms live in memory and vanish on restart. Temporary uploads, voice recordings and mixes are stored in `.sessions/`. The server deletes a room when the last player leaves or after two hours without requests. An abrupt shutdown may leave old session files. After stopping all game processes you can remove stale session folders. Live clips, portraits and mixes require a browser cookie tied to an active lobby member. Account players also need their current signed-in session. Leaving or being removed from a room revokes that membership for future media requests. Individual library files require a signed-in session with access to that item.

## Checks

Run `py -m unittest -v`. The tests use a temporary loopback server and separate test database. They cover simultaneous role claims, ownership, host transfer, audio timing, a shared premiere timestamp, a 190-second full video, 360p conversion, account sign-in and sign-out, private take access and independent removal of shared videos.
