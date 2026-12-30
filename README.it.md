<p align="center"><img src="assets/palantreel.svg" width="128" alt="Palantreel"></p>

# Palantreel

> **One stone to find them all, and in the library bind them.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Interfaccia web e servizi in background che trasformano un provider **Xtream Codes** in una libreria ordinata di film e serie: sincronizzazione `.strm`, download, proxy di riproduzione e controllo durate, con integrazione opzionale **Emby**, **Jellyfin** e **Silo**.

In precedenza *Xtream VOD Downloader*. Container, cartelle e impostazioni mantengono i vecchi nomi.

**Lingue:** [English](README.md) · Italiano (selezionabile in Impostazioni → Generali)

---

## Funzionalità

| Modalità | Descrizione |
|----------|-------------|
| **Manuale** | Sfoglia il catalogo Xtream, cerca, seleziona e scarica con barra di avanzamento |
| **Automatica** | Monitora Emby e/o Jellyfin; accoda gli episodi `.strm` successivi; mette in pausa il download durante lo streaming dallo stesso host Xtream |

Altre funzioni:

- **Sincronizzazione libreria `.strm`**: scrive film e serie del provider come file `.strm`, a richiesta o ogni notte
- **Proxy di riproduzione** (porta 8510): i file `.strm` puntano a questo computer, così le credenziali del provider non vi sono scritte e il suo indirizzo può cambiare
- **Filtro registrazioni dal cinema**: trattiene i film che sembrano ripresi in sala finché non decidi o non arriva una versione buona
- **Lingua audio richiesta** (spenta di base): salta i film non disponibili nella tua lingua
- **Una connessione alla volta**: le richieste al provider si alternano e si fermano se blocca l'indirizzo
- **Controllo durate**, ricerca sottotitoli e salto delle intro
- **Emby, Jellyfin e Silo**, uno o più insieme
- **Semaforo stato** — vedi subito quali server sono monitorati nella Home
- **Test connessione** — verifica URL, API key e username di Emby/Jellyfin prima di salvare
- Barra di avanzamento download (manuale e automatica)
- Dashboard watcher in tempo reale (riproduzione, coda, cooldown, log)
- Cronologia ultime riproduzioni e download
- Pausa/ripresa download durante riproduzione `.strm`
- Prompt opzionale per eliminare i file locali a serie completata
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

Vedi [README.md](README.md) (sezione *Project layout*) per la struttura completa.

I dati runtime sono in `.data/` (esclusi da git): credenziali, impostazioni watcher, stato, cronologie.

Esempio configurazione: `config/examples/auto_download.json.example`

---

## Comportamento download automatico

1. Interroga le sessioni attive su ogni media server **abilitato** (Emby e/o Jellyfin).
2. A fine episodio, cerca in libreria gli episodi successivi presenti come `.strm`.
3. Risolve l'URL Xtream (dal contenuto `.strm` o dal nome nel catalogo).
4. Scarica un episodio alla volta in `/download/tv` (o secondo percorso TV).
5. Attende un cooldown (default 90s) salvo pausa per riproduzione.
6. Mette in pausa yt-dlp se riproduci un `.strm` dallo stesso dominio Xtream.

Se entrambi i server sono abilitati, la visione su uno qualsiasi dei due avvia i download. Un errore su un server non blocca il monitoraggio dell'altro.

---

## Sviluppo locale

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export DATA_DIR=./.data
mkdir -p .data downloads/movies downloads/tv

python watcher_daemon.py &
python stream_proxy.py &
streamlit run app.py
```

Richiede **ffmpeg** e **yt-dlp** nel `PATH`.

---

## Variabili d'ambiente

| Variabile | Default | Descrizione |
|-----------|---------|-------------|
| `UI_LANG` | `en` | Lingua interfaccia (`en` o `it`) |
| `UI_PASSWORD` | — | Password dell'interfaccia web (vuoto = nessuna) |
| `STREAM_PROXY_HOST` | — | Nome o IP con cui i player raggiungono questo computer |
| `TMDB_API_KEY` | — | Chiave TMDB, per titoli, anni e date di uscita |
| `TMDB_LANGUAGE` | `en-US` | Lingua dei titoli TMDB (`it-IT` per l'italiano) |
| `OPENSUBTITLES_API_KEY` | — | Chiave per la ricerca dei sottotitoli |
| `DATA_DIR` | `/app/.data` | Cartella config e stato |
| `PUID` / `PGID` | `1000` | Proprietario file scaricati |
| `EMBY_URL` | — | URL Emby predefinito (opzionale) |
| `EMBY_API_KEY` | — | API key Emby predefinita |
| `EMBY_USERNAME` | — | Utente Emby predefinito |
| `JELLYFIN_URL` | — | URL Jellyfin predefinito (opzionale) |
| `JELLYFIN_API_KEY` | — | API key Jellyfin predefinita |
| `JELLYFIN_USERNAME` | — | Utente Jellyfin predefinito |

Vedi `.env.example` per i percorsi Docker.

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
