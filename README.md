# Vaillant Ignition Monitor

Piccola applicazione Docker in sola lettura che si collega a **myVAILLANT** tramite [myPyllant](https://github.com/signalkraft/mypyllant-component), registra le accensioni del bruciatore e le mostra in una dashboard web responsive.

Nata per una caldaia **Vaillant ecoTEC intro**, funziona con gli impianti supportati da myPyllant.

## Caratteristiche

- Polling periodico dell'API myVAILLANT (default ogni 5 minuti).
- Storico delle accensioni con inizio, fine e durata.
- Conteggio accensioni, tempo totale e durata media della giornata.
- Campionamenti di temperatura esterna, temperatura interna e umidità interna.
- Snapshot completo dei dati restituiti dall'API a ogni polling (JSON compresso in SQLite).
- Dashboard mobile-friendly con:
  - grafico delle temperature interna/esterna;
  - barre del tempo di accensione;
  - intervalli selezionabili: ora, giorno, settimana, mese, anno.
- SQLite persistente nel volume `./data`.
- Endpoint diagnostico per capire quali dati Vaillant vengono letti.
- Container non-root, con healthcheck e senza capabilities aggiuntive.

## Come funziona

```text
API myVAILLANT
      |
      v
  myPyllant  --(polling ogni POLL_INTERVAL)-->  FastAPI
                                                   |
                                                   v
                                                SQLite
                                                   |
                                                   v
                                          Dashboard web / API JSON
```

Ogni controllo salva uno stato, un campionamento e uno snapshot completo. Quando il bruciatore passa da OFF a ON viene aperto un evento; al passaggio ON -> OFF l'evento viene chiuso e ne viene calcolata la durata.

Ogni polling legge i dati base necessari a bruciatore e temperature. La sessione myPyllant viene riutilizzata tra i polling: il login avviene solo alla scadenza del token, mentre case, timezone e control identifier restano in cache. Il polling base scende così a circa 2 chiamate API per ciclo. Ogni `FULL_DATA_INTERVAL` secondi (default un'ora) vengono richiesti anche i dati opzionali disponibili (stato connessione, codici diagnostici, RTS, MPC, energy management, EEBUS, Ambisense) per arricchire lo snapshot. Se una di queste chiamate non è supportata o fallisce, l'app ripiega automaticamente sulla lettura base senza interrompere il monitoraggio. Se Vaillant risponde con un errore di quota (`403`), il polling attende il tempo indicato nella risposta (`Quota will be replenished in HH:MM:SS`), con un fallback di 3 ore se il tempo non è presente, evitando richieste ripetute durante il blocco. La scadenza del blocco viene salvata nel database: se il container viene riavviato durante l'attesa, il polling riprende solo alla scadenza senza consumare altra quota.

Lo storico parte dal primo avvio: non viene recuperato retroattivamente da Vaillant.

## Requisiti

- Docker
- Docker Compose v2 (`docker compose`)

## Avvio rapido

1. Copia il file di configurazione e inserisci le credenziali myVAILLANT:

   ```bash
   cp .env.example .env
   ```

   Modifica almeno:

   ```dotenv
   VAILLANT_USERNAME=la_tua_email
   VAILLANT_PASSWORD=la_tua_password
   ```

2. Avvia l'applicazione:

   ```bash
   ./start.sh
   ```

   In alternativa:

   ```bash
   docker compose up -d --build
   ```

3. Apri la dashboard su [http://localhost:8099](http://localhost:8099) (o sulla porta impostata in `WEB_PORT`).

Per fermare il servizio:

```bash
./stop.sh
```

I dati restano in `./data`.

## Configurazione

Tutte le variabili si trovano in `.env` (parti da `.env.example`).

| Variabile | Default | Descrizione |
| --- | --- | --- |
| `VAILLANT_USERNAME` | - | Email dell'account myVAILLANT. Obbligatoria. |
| `VAILLANT_PASSWORD` | - | Password dell'account myVAILLANT. Obbligatoria. |
| `VAILLANT_BRAND` | `vaillant` | Brand dell'impianto. |
| `VAILLANT_COUNTRY` | `italy` | Paese dell'account. |
| `POLL_INTERVAL` | `300` | Secondi tra due controlli. Minimo 10. |
| `FULL_DATA_INTERVAL` | `3600` | Secondi tra due letture complete dei dati opzionali. Minimo 60. |
| `TIMEZONE` | `Europe/Rome` | Fuso orario usato da UI, aggregazioni e container. |
| `DATABASE_PATH` | `/data/vaillant.db` | Percorso del database dentro il container. |
| `BACKUP_INTERVAL` | `21600` | Secondi tra due backup automatici del database. Minimo 60. |
| `BACKUP_KEEP` | `30` | Numero di backup da conservare; i più vecchi vengono eliminati. |
| `BACKUP_DIR` | `<cartella DB>/backups` | Cartella dei backup; di default `/data/backups` nel container. |
| `SNAPSHOT_KEEP_DAYS` | `0` | Giorni di snapshot completi da conservare. `0` disabilita la retention. |
| `BURNER_MODE` | `auto` | Strategia di rilevamento del bruciatore. Vedi sotto. |
| `DERIVE_COOLING` | `false` | Se `true`, considera accensione anche la richiesta di raffrescamento. |
| `API_TIMEOUT` | `120` | Timeout in secondi per ogni chiamata a Vaillant. Minimo 5. |
| `WEB_PORT` | `8099` | Porta esposta sul host. La porta interna del container resta `8080`. |
| `PUID` / `PGID` | `1000` | UID/GID usati dal processo nel container e proprietari di `./data`. |
| `LOG_LEVEL` | `INFO` | Livello dei log (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

## Rilevamento del bruciatore

Non tutti gli impianti espongono un campo diretto per lo stato fiamma/bruciatore. La modalità `BURNER_MODE` decide come comportarsi:

- **`auto`** (default): usa il campo esplicito del bruciatore se disponibile; altrimenti deduce lo stato dalla richiesta di calore (riscaldamento o acqua calda sanitaria).
- **`explicit`**: usa solo un campo esplicito di bruciatore/fiamma. Se non esiste, il controllo fallisce.
- **`derived`**: usa solo la richiesta di calore, ignorando eventuali campi espliciti.

Quando lo stato è derivato, la dashboard mostra un avviso: la richiesta di calore **non garantisce** che il bruciatore sia realmente acceso.

Per verificare quali campi sono stati trovati sul proprio impianto:

```bash
curl http://localhost:8099/api/diagnostics
```

La sezione `Diagnostica` nella dashboard mostra gli stessi dati in forma leggibile, insieme all'ultimo snapshot completo dell'API (`latest_snapshot`).

## Dashboard e API

La dashboard è disponibile su `/`.

Endpoint JSON:

| Endpoint | Descrizione |
| --- | --- |
| `GET /api/status` | Stato corrente, ultimo controllo, strategia, clima e avvisi. |
| `GET /api/summary` | Riepilogo di oggi: accensioni, secondi totali, media, stato attuale. |
| `GET /api/events?limit=100&page=1` | Eventi di accensione, dal più recente. Accetta `period`, `start`, `end` come `/api/history`; il totale è nell'header `X-Total-Count`. |
| `GET /api/samples?limit=100&page=1` | Campionamenti climatici, con gli stessi filtri e paginazione degli eventi. |
| `GET /api/history?period=day` | Serie aggregata per i grafici. Periodi: `hour`, `day`, `week`, `month`, `year`. |
| `GET /api/history?period=custom&start=YYYY-MM-DD&end=YYYY-MM-DD` | Serie aggregata su un intervallo di date scelto. |
| `GET /api/daily?days=14` | Aggregazione giornaliera classica (1-90 giorni). |
| `GET /api/diagnostics` | Dati diagnostici sui campi Vaillant rilevati e ultimo snapshot completo. |
| `GET /api/snapshots?limit=20` | Snapshot completi salvati, dal più recente. |
| `GET /api/snapshots/latest` | Ultimo snapshot completo. |
| `GET /api/health` | Healthcheck usato anche da Docker. |

Esempio:

```bash
curl "http://localhost:8099/api/history?period=week"
```

## Dati e persistenza

- Database SQLite: `./data/vaillant.db` sul host, `/data/vaillant.db` nel container.
- Tabelle principali: `events`, `state`, `samples`, `snapshots`, `metadata`.
- Ogni polling salva in `snapshots` il payload di `System.prepare_dict()`: impianto, zone, circuiti, ACS e dispositivi. Ogni `FULL_DATA_INTERVAL` secondi lo snapshot include anche i dati opzionali disponibili (RTS/MPC, energy management, EEBUS, diagnostica e stato connessione).
- Il payload JSON viene compresso con gzip prima di essere scritto (per questo impianto circa 3 KB per snapshot).
- Con `SNAPSHOT_KEEP_DAYS` maggiore di zero gli snapshot più vecchi vengono eliminati una volta al giorno e il database viene compattato con `VACUUM` per restituire lo spazio su disco. A `0` (default) gli snapshot restano per sempre.
- Lo schema viene creato automaticamente al primo avvio e migrato in modo automatico se necessario.
- `./data` e `.env` sono esclusi da Git.

Per azzerare completamente lo storico:

```bash
./stop.sh
rm -f data/vaillant.db data/vaillant.db-wal data/vaillant.db-shm
./start.sh
```

## Backup

L'app crea automaticamente una copia del database all'avvio e poi ogni `BACKUP_INTERVAL` secondi (default 6 ore). Il backup viene eseguito dallo stesso processo Python dentro il container, nella cartella montata `/data/backups` (sul host `./data/backups`).

Ogni copia viene creata con l'API di backup di SQLite, necessaria perché il database è in modalità WAL, verificata con `PRAGMA integrity_check` e salvata con permessi `0600`. I file più vecchi oltre `BACKUP_KEEP` vengono eliminati automaticamente. Per mantenere una sola copia basta impostare `BACKUP_KEEP=1`.

I backup sono file SQLite completi e indipendenti:

```text
data/backups/vaillant-YYYYMMDD-HHMMSS.db
```

Per ripristinare un backup:

```bash
./stop.sh
cp data/backups/vaillant-YYYYMMDD-HHMMSS.db data/vaillant.db
rm -f data/vaillant.db-wal data/vaillant.db-shm
./start.sh
```

Tieni una copia anche su un altro disco, NAS o storage remoto: un backup sullo stesso disco non protegge da guasti hardware.

## Sviluppo locale e test

Richiede Python 3.12.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

Per avviare il server senza Docker:

```bash
export DATABASE_PATH=./data/vaillant.db
uvicorn app.main:app --reload
```

La dashboard sarà su [http://localhost:8000](http://localhost:8000). Le credenziali vengono lette dal file `.env` nella root del progetto.

## Struttura del progetto

```text
.
├── app/
│   ├── config.py        # Lettura variabili d'ambiente
│   ├── database.py      # SQLite, eventi, campioni e migrazioni
│   ├── history.py       # Aggregazioni per i grafici
│   ├── main.py          # FastAPI, polling loop, endpoint
│   ├── timeutil.py      # Utility di data/ora e fusi orari
│   ├── vaillant.py      # Login myPyllant e rilevamento bruciatore
│   └── templates/
│       └── index.html   # Dashboard responsive
├── tests/               # Test pytest
├── data/                # Database e backup persistenti (runtime)
├── Dockerfile
├── docker-compose.yml
├── start.sh
├── stop.sh
├── .env.example
└── README.md
```

## Risoluzione problemi

### La dashboard resta su "Connessione in corso"

Controlla i log:

```bash
docker compose logs -f
```

Verifica anche credenziali, accesso all'account myVAILLANT e connettività verso l'API. La dashboard e le API inviano `Cache-Control: no-store`, quindi una pagina vecchia non dovrebbe essere servita dalla cache.

### Nessuna accensione registrata

- Lo storico inizia dal primo avvio: attendi almeno un paio di cicli di polling.
- Con `BURNER_MODE=derived` o `auto` senza campo esplicito, le accensioni vengono dedotte dalla richiesta di calore.
- Controlla `/api/diagnostics` per vedere strategia, campi rilevati e ultimo snapshot completo.
- Se la caldaia è in standby e non c'è richiesta di calore, è normale non vedere eventi.

### Permessi su `./data`

Il container gira con `PUID:PGID` (default `1000:1000`). Se il database non è scrivibile, imposta i tuoi ID:

```bash
id -u
id -g
```

Poi aggiorna `.env`:

```dotenv
PUID=1000
PGID=1000
```

### Porta già in uso

Cambia `WEB_PORT` in `.env` e riavvia:

```bash
./stop.sh
./start.sh
```

## Sicurezza e privacy

- `.env` contiene le credenziali myVAILLANT: non committarlo e non condividerlo.
- L'applicazione è in sola lettura verso Vaillant: non invia comandi alla caldaia.
- Dashboard e API **non hanno autenticazione**. Se esposte oltre la rete locale, mettile dietro un reverse proxy con autenticazione o limita l'accesso con firewall/VPN.
- Gli snapshot contengono dati dettagliati dell'impianto (dispositivi, seriali, configurazione, eventuale indirizzo della casa): trattali come dati sensibili.
- Il container gira come utente non-root, con `no-new-privileges` e tutte le capabilities rimosse.

## Limiti

- Lo storico non è retroattivo: dipende da quando l'applicazione è in esecuzione.
- La precisione delle durate è limitata da `POLL_INTERVAL`.
- Il rilevamento derivato può sovrastimare o sottostimare le accensioni reali.
- L'API myVAILLANT applica una quota di chiamate per account, condivisa con l'app myVAILLANT e con altri client: alcuni endpoint (per esempio `/homes`) ne concedono pochissime. Se compare `Quota Vaillant esaurita`, l'app aspetta la scadenza indicata; per consumare meno quota conviene alzare `POLL_INTERVAL` (10-15 minuti) e `FULL_DATA_INTERVAL`.
- Gli snapshot completi crescono nel tempo (circa 3 KB per polling): imposta `SNAPSHOT_KEEP_DAYS` per limitarli, oppure svuota la tabella `snapshots` o elimina il database.
