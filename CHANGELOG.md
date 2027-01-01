# Changelog

## Unreleased

- The required audio language now applies to new seasons of series too. The sync reads the audio tags of one episode per new season, at most 30 seasons per sync; the others wait for the next one. Seasons already in the library and seasons without a language tag are kept. The first sync of an empty library is not checked.

## 3.6.0

- Silo: when you remove a series from Continue Watching, Home offers to delete its local files and restore the `.strm` files. Its new episodes are no longer downloaded until you watch it again.
- Deleting a series now checks the provider first. Episodes whose `.strm` cannot be restored stay on disk, and nothing is deleted when the provider does not answer.
- A series is restored from the same provider entry used by the `.strm` sync. Before, a title such as "Andor" could be matched to a different show.

## 3.5.2

- The intro analysis runs only for episodes played on Jellyfin, the only server that accepts its results. With Emby or Silo it could download samples for nothing. Automatic subtitles still work with every server.

## 3.5.1

- The code is now in the `palantreel` folder and the tests in `tests`. Nothing changes in how Palantreel works or is updated.
- READMEs completed: Silo, all the settings, the data files and the start without Docker.

## 3.5.0

First official release, with a ready-made Docker image for Intel/AMD and ARM computers.

- First-run setup in six steps, with a test for every connection.
- Optional password for the web page, remembered by the browser for 30 days.
- `.strm` library sync, playback proxy, automatic download of the next episodes, duration check, subtitles search and intro skipping, with Emby, Jellyfin and Silo.
- Movies that look recorded in a cinema wait for your decision.
- Optional required audio language.
- Settings, credentials and the proxy registry can now be read only by the user that runs Palantreel.

Installs made from the source code need `docker compose up -d --build` once.
