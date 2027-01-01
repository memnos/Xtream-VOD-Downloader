<p align="center"><img src="assets/palantreel.svg" width="128" alt="Palantreel"></p>

# Palantreel

> **One stone to find them all, and in the library bind them.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Palantreel trasforma i film e le serie del tuo provider Xtream Codes in una libreria ordinata per Jellyfin, Emby o Silo**, e la tiene aggiornata ogni notte. Continui a usare il player che preferisci.

![Pagina iniziale di Palantreel](docs/screenshots/home.it.jpg)

**Lingue:** [English](README.md) · Italiano (selezionabile in Impostazioni → Generali)

## Fa per te?

**Sì, se** hai già un tuo account Xtream Codes e un media server, e vuoi:

- una libreria con i titoli in ordine, senza scaricare tutto;
- che i film che sembrano registrati al cinema restino in attesa di una tua decisione e, se vuoi, solo la lingua audio che scegli;
- restare nei limiti di un provider che permette **una sola connessione**.

**E lavora mentre guardi.** Tre automazioni, tutte facoltative:

- ⬇️ **Download automatico**: avvii un episodio e i successivi vengono scaricati, uno alla volta, con una pausa mentre guardi in streaming.
- ⏭️ **Intro e sottotitoli**: trova la sigla di ogni episodio e aggiunge il pulsante *Salta intro* (solo Jellyfin), e cerca i sottotitoli nella tua lingua.
- 💬 **Richiedi sottotitoli**: cerchi un film o una serie già in libreria e ottieni i sottotitoli quando vuoi.

**No, se** cerchi la TV in diretta o la guida programmi, più account insieme o una fonte di contenuti: Palantreel non ha nessuna di queste cose.

| Catalogo film | Configurazione iniziale |
|---|---|
| ![Catalogo film](docs/screenshots/movies.it.jpg) | ![Ultimo passo della configurazione iniziale](docs/screenshots/setup.it.jpg) |

<sub>Schermate con dati di esempio.</sub>

**[Installalo in tre passi](#avvio-rapido-docker)** · [Novità](CHANGELOG.md) · [Segnala un problema](https://github.com/memnos/Palantreel/issues/new/choose)

In precedenza *Xtream VOD Downloader*. Costruendolo dal sorgente, container e cartelle mantengono i vecchi nomi.

---

## Funzionalità

| Modalità | Descrizione |
|----------|-------------|
| **Manuale** | Sfoglia il catalogo Xtream, cerca, seleziona e scarica con barra di avanzamento |
| **Automatica** | Monitora Emby, Jellyfin e Silo; accoda gli episodi `.strm` successivi; mette in pausa il download durante lo streaming dallo stesso host Xtream |

Altre funzioni:

- **Sincronizzazione libreria `.strm`**: scrive film e serie del provider come file `.strm`, a richiesta o ogni notte
- **Proxy di riproduzione** (porta 8510): i file `.strm` puntano a questo computer, così le credenziali del provider non vi sono scritte e il suo indirizzo può cambiare
- **Filtro registrazioni dal cinema**: trattiene i film che sembrano ripresi in sala finché non decidi o non arriva una versione buona
- **Lingua audio richiesta** (spenta di base): salta i film e le stagioni nuove non disponibili nella tua lingua
- **Una connessione alla volta**: le richieste al provider si alternano e si fermano se blocca l'indirizzo
- **Controllo durate**, ricerca e traduzione dei sottotitoli, salto delle intro
- **Configurazione iniziale guidata** e password facoltativa per la pagina web
- **Emby, Jellyfin e Silo**, uno o più insieme
- **Semaforo stato** — vedi subito quali server sono monitorati nella Home
- **Test connessione** — verifica URL, API key e username di ogni media server prima di salvare
- Barra di avanzamento download (manuale e automatica)
- Dashboard watcher in tempo reale (riproduzione, coda, cooldown, log)
- Cronologia ultime riproduzioni e download
- Pausa/ripresa download durante riproduzione `.strm`
- Prompt opzionale per eliminare i file locali a serie completata, o abbandonata su Silo (tolta da «Continua a guardare»)
- Filtro categorie nascoste per cataloghi grandi
- Interfaccia **inglese / italiano**

---

## Dove si trova ogni funzione

| Sezione | Pagine |
|---------|--------|
| **Home** | Stato dei server, attività in corso, serie da liberare, ultimi arrivi |
| **Catalogo** | Film, Serie: griglia con ricerca e download manuale |
| **Libreria** | Sincronizzazione `.strm`, Stagioni complete, Film locali, Controllo durate |
| **Automazioni** | Download automatico, Intro e sottotitoli, Richiedi sottotitoli |
| **Impostazioni** | Connessioni, Generali, Proxy di riproduzione, Manutenzione |

Le opzioni di una sola funzione stanno nel pannello **Opzioni** della sua pagina. Account, server, chiavi e opzioni condivise stanno in **Impostazioni**.

## Avvio rapido (Docker)

Serve Docker con Compose, su un computer Intel/AMD o ARM.

### 1. Scarica un file

```bash
mkdir palantreel && cd palantreel
curl -LO https://github.com/memnos/Palantreel/releases/latest/download/docker-compose.yml
```

### 2. Scegli le cartelle (facoltativo)

Senza modifiche resta tutto in questa cartella. Per usarne altre, scrivile in un file chiamato `.env` accanto a `docker-compose.yml`:

```bash
TZ=Europe/Rome
PUID=1000
PGID=1000
UI_LANG=it
MOVIES_PATH=/percorso/film
TV_PATH=/percorso/serie
STRM_MOVIES_PATH=/percorso/strm/film
STRM_SERIES_PATH=/percorso/strm/serie
```

### 3. Avvia

```bash
docker compose up -d
```

Apri **http://localhost:8501**

### 4. Configurazione iniziale

Alla prima apertura della pagina, una procedura in sei passi chiede:

1. Lingua e una password facoltativa per la pagina web.
2. L'account del fornitore **Xtream**, che viene provato prima di proseguire.
3. Il media server: **Silo**, **Jellyfin** o **Emby** (facoltativo).
4. Una chiave gratuita [TMDB](https://www.themoviedb.org/settings/api) (facoltativa) e la lingua audio richiesta, se ne vuoi una.
5. Il nome o l'IP con cui i player raggiungono questo computer.
6. Le categorie da tenere, poi la prima sincronizzazione.

Tutto si può cambiare dopo in **Impostazioni**. Alla fine aggiungi le cartelle `.strm` al media server come librerie. Per scaricare da solo gli episodi successivi, attivalo in **Automazioni → Download automatico → Opzioni**.

La **Home** mostra un punto verde quando un server è abilitato, configurato, il watcher è attivo e il download automatico è acceso. Il punto grigio significa che quel server non viene monitorato.

> **Media server sulla stessa macchina:** `network_mode: host` permette di usare `http://localhost:8096`.  
> **Media server su altro PC:** usa l'IP LAN, es. `http://192.168.1.10:8096`.  
> Emby e Jellyfin spesso usano porte diverse — imposta l'URL corretto per ciascuno.

### Aggiornamento

```bash
docker compose pull && docker compose up -d
```

Ricarica la pagina con Ctrl+F5. Le novità sono in [CHANGELOG.md](CHANGELOG.md). Per restare su una versione, aggiungi per esempio `PALANTREEL_VERSION=3.5.0` a `.env`.

### Costruirlo dal codice sorgente

```bash
git clone https://github.com/memnos/Palantreel.git
cd Palantreel
cp .env.example .env
docker compose up -d --build
```

Qui il container si chiama `xtream-downloader` e i dati stanno in `.data`. Dopo un `git pull`, ripeti l'ultimo comando.

---

## Struttura progetto

```
├── app.py                # Interfaccia web: pagine e navigazione
├── watcher_daemon.py     # Avvia il monitoraggio e i lavori notturni
├── stream_proxy.py       # Avvia il proxy di riproduzione
├── palantreel/
│   ├── ui/               # Un modulo per pagina, avvio guidato, login, tema
│   ├── strm/             # Sincronizzazione .strm, stagioni, durate, filtro cinema
│   ├── servers/          # Emby, Jellyfin e Silo
│   ├── subtitles/        # Ricerca e traduzione sottotitoli, salto intro
│   ├── core.py           # API Xtream, download, percorsi, impostazioni
│   ├── stream_proxy.py   # Proxy di riproduzione
│   ├── provider_gate.py  # Una connessione al provider alla volta
│   ├── tmdb.py           # Titoli, anni, date di uscita
│   ├── i18n.py           # Testi in inglese e italiano
│   └── …
├── tests/
├── deploy/               # docker-compose.yml per l'immagine pronta
├── config/examples/      # Impostazioni di esempio (senza segreti)
├── plugins/              # Plugin Emby facoltativo che unisce i doppioni
└── scripts/              # Aiuti per la costruzione senza rete
```

### Dati salvati in locale (non in git)

È tutto nella cartella dei dati: `data` con l'immagine pronta, `.data` se costruito dal sorgente. La può leggere solo l'utente che esegue Palantreel.

| File | Contenuto |
|------|-----------|
| `app_settings.json` | Lingua, password web (solo hash), stato della configurazione iniziale |
| `xtream_credentials.json` | Account del provider |
| `auto_download.json` | Media server, download automatico, proxy, sottotitoli |
| `strm_sync.json` | Opzioni della sincronizzazione e chiave TMDB |
| `proxy_registry.json`, `proxy_keys/` | Quale flusso riproduce ogni file `.strm`. **Fanne una copia**: senza, i file `.strm` esistenti smettono di funzionare |
| `cam_review.json` | Film in attesa di una tua decisione |
| `playback_history.json`, `download_history.json` | Attività recenti |

Gli altri file sono cache e stati dei lavori, e vengono ricreati se mancano.

---

## Comportamento download automatico

1. Interroga le sessioni attive su ogni media server **abilitato** (Emby, Jellyfin, Silo).
2. A fine episodio, cerca in libreria gli episodi successivi presenti come `.strm`.
3. Risolve l'URL Xtream (dal contenuto `.strm` o dal nome nel catalogo).
4. Scarica un episodio alla volta in `/download/tv`.
5. Attende un cooldown (default 90s) salvo pausa per riproduzione.
6. Mette in pausa yt-dlp se riproduci un `.strm` dallo stesso dominio Xtream.

Se sono abilitati più server, la visione su uno qualsiasi avvia i download. Un errore su un server non blocca il monitoraggio degli altri.

---

## Sviluppo (senza Docker)

Su Linux, con Python 3.10 o successivo e **ffmpeg** nel `PATH`:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Le cartelle dei download hanno un percorso fisso
sudo mkdir -p /download/movies /download/tv
sudo chown -R "$USER" /download

export DATA_DIR="$PWD/.data"
export STRM_MOVIES_PATH="$PWD/strm/movies" STRM_SERIES_PATH="$PWD/strm/series"
mkdir -p "$STRM_MOVIES_PATH" "$STRM_SERIES_PATH"

python watcher_daemon.py &
python stream_proxy.py &
streamlit run app.py
```

I test si lanciano con `python -W ignore -m unittest`.

---

## Variabili d'ambiente

| Variabile | Default | Descrizione |
|-----------|---------|-------------|
| `UI_LANG` | `en` | Lingua interfaccia (`en` o `it`) |
| `UI_PASSWORD` | — | Password dell'interfaccia web (vuoto = nessuna) |
| `STREAM_PROXY_HOST` | — | Nome o IP con cui i player raggiungono questo computer |
| `STREAM_PROXY_PORT` | `8510` | Porta del proxy di riproduzione |
| `TMDB_API_KEY` | — | Chiave TMDB, per titoli, anni e date di uscita |
| `TMDB_LANGUAGE` | `en-US` | Lingua dei titoli TMDB (`it-IT` per l'italiano) |
| `OPENSUBTITLES_API_KEY` | — | Chiave per la ricerca dei sottotitoli |
| `OPENSUBTITLES_USERNAME` / `OPENSUBTITLES_PASSWORD` | — | Account OpenSubtitles |
| `DEEPL_API_KEY` | — | Chiave DeepL, per tradurre i sottotitoli |
| `DATA_DIR` | `/app/.data` | Cartella config e stato |
| `PUID` / `PGID` | `1000` | Proprietario file scaricati |
| `EMBY_URL` | — | URL Emby predefinito (opzionale) |
| `EMBY_API_KEY` | — | API key Emby predefinita |
| `EMBY_USERNAME` | — | Utente Emby predefinito |
| `JELLYFIN_URL` | — | URL Jellyfin predefinito (opzionale) |
| `JELLYFIN_API_KEY` | — | API key Jellyfin predefinita |
| `JELLYFIN_USERNAME` | — | Utente Jellyfin predefinito |
| `SILO_URL` | — | URL Silo predefinito (opzionale) |
| `SILO_API_KEY` | — | API key Silo predefinita |
| `SILO_USERNAME` | — | Utente Silo predefinito |

Quasi tutte si impostano dalla pagina web, che è il modo più semplice. Con Docker, una variabile che non compare già sotto `environment:` in `docker-compose.yml` va aggiunta lì. Per i percorsi delle cartelle vedi `.env.example`.

---

## Sicurezza

- **Non esporre le porte 8501 e 8510 su internet.** Per usarle da fuori serve una VPN, per esempio Tailscale.
- L'interfaccia web non ha password finché non la imposti nella configurazione iniziale o in **Impostazioni → Generali** (`UI_PASSWORD` in `.env` ha la precedenza). Viene salvato solo un hash. Se la dimentichi, scrivi `"password": ""` in `app_settings.json`, nella cartella dei dati. Viaggia in chiaro, quindi protegge solo dalle altre persone in rete.
- Il proxy di riproduzione non chiede mai una password, perché i player non saprebbero rispondere: chi raggiunge la porta 8510 può riprodurre la tua libreria.
- Non pubblicare mai `.data/`, `.env` o credenziali vere.

## Note legali

Palantreel non contiene film, serie, canali o abbonamenti e non indica dove trovarli. Funziona solo con un account di un provider che hai già. Usalo solo con contenuti a cui hai diritto di accedere. Non è affiliato a Xtream Codes, Emby, Jellyfin, Silo, TMDB o OpenSubtitles.

---

## Supporto

Se questo progetto ti è utile, puoi offrirmi una birra:

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-supporto-yellow?logo=buy-me-a-coffee&logoColor=white)](https://buymeacoffee.com/memnos)

---

## Licenza

MIT — vedi [LICENSE](LICENSE).
