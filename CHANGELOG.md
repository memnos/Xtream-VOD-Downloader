# Changelog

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
