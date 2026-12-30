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

- **Doppio media server** — monitora Emby, Jellyfin o entrambi contemporaneamente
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

### 1. Clone

```bash
git clone https://github.com/memnos/Xtream-VOD-Downloader.git
cd Xtream-VOD-Downloader
```

### 2. Percorsi

```bash
cp .env.example .env
mkdir -p downloads/movies downloads/tv downloads/tv2 .data
```

Modifica `.env` per cartelle personalizzate o `UI_LANG=it`.

### 3. Avvio

```bash
docker compose up -d --build
```

Apri **http://localhost:8501**

### 4. Configurazione iniziale

1. Inserisci host, username e password **Xtream** in **Impostazioni → Connessioni**.
2. Nella stessa pagina, scheda **Emby**, **Jellyfin** o **Silo**: spunta **Monitora**, compila URL / API key / username, usa **Prova connessione** e salva.
3. In **Automazioni → Download automatico** apri **Opzioni**, abilita il **download automatico** e salva.

La **Home** mostra un punto verde quando un server è abilitato, configurato, il watcher è attivo e il download automatico è acceso. Il punto grigio significa che quel server non viene monitorato.

> **Media server sulla stessa macchina:** `network_mode: host` permette di usare `http://localhost:8096`.  
> **Media server su altro PC:** usa l'IP LAN, es. `http://192.168.1.10:8096`.  
> Emby e Jellyfin spesso usano porte diverse — imposta l'URL corretto per ciascuno.

### Aggiornamento da versioni precedenti

Le configurazioni con il vecchio campo `media_server` vengono migrate automaticamente all'avvio. Se usavi solo Jellyfin, le credenziali passano alla sezione Jellyfin; chi usava solo Emby mantiene Emby attivo.

Dopo aver scaricato il codice aggiornato, ricostruisci il container:

```bash
docker compose up -d --build
```

Ricarica la pagina con Ctrl+F5 e controlla il numero di build nella barra laterale.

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
mkdir -p .data downloads/movies downloads/tv downloads/tv2

python watcher_daemon.py &
streamlit run app.py
```

Richiede **ffmpeg** e **yt-dlp** nel `PATH`.

---

## Variabili d'ambiente

| Variabile | Default | Descrizione |
|-----------|---------|-------------|
| `UI_LANG` | `en` | Lingua interfaccia (`en` o `it`) |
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

## Supporto

Se questo progetto ti è utile, puoi offrirmi una birra:

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-supporto-yellow?logo=buy-me-a-coffee&logoColor=white)](https://buymeacoffee.com/memnos)

---

## Licenza

MIT — vedi [LICENSE](LICENSE).
