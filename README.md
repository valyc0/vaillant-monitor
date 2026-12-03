# Vaillant Ignition Monitor

Piccola applicazione Docker in sola lettura che si collega a **myVAILLANT** tramite [myPyllant](https://github.com/signalkraft/mypyllant-component), registra le accensioni del bruciatore e le mostra in una dashboard web responsive.

Nata per una caldaia **Vaillant ecoTEC intro**, funziona con gli impianti supportati da myPyllant.

## Caratteristiche

- Polling periodico dell'API myVAILLANT (default ogni 5 minuti).
- Storico delle accensioni con inizio, fine e durata.
- Conteggio accensioni, tempo totale e durata media della giornata.
- Campionamenti di temperatura esterna, temperatura interna e umidità interna.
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

Ogni controllo salva uno stato e un campionamento. Quando il bruciatore passa da OFF a ON viene aperto un evento; al passaggio ON -> OFF l'evento viene chiuso e ne viene calcolata la durata.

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

3. Apri la dashboard su [http://localhost:8080](http://localhost:8080) (o sulla porta impostata in `WEB_PORT`).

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
| `TIMEZONE` | `Europe/Rome` | Fuso orario usato da UI, aggregazioni e container. |
| `DATABASE_PATH` | `/data/vaillant.db` | Percorso del database dentro il container. |
| `BURNER_MODE` | `auto` | Strategia di rilevamento del bruciatore. Vedi sotto. |
| `DERIVE_COOLING` | `false` | Se `true`, considera accensione anche la richiesta di raffrescamento. |
| `API_TIMEOUT` | `120` | Timeout in secondi per ogni chiamata a Vaillant. Minimo 5. |
| `WEB_PORT` | `8080` | Porta esposta sul host. |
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
curl http://localhost:8080/api/diagnostics
```

La sezione `Diagnostica` nella dashboard mostra gli stessi dati in forma leggibile.

## Dashboard e API

La dashboard è disponibile su `/`.

Endpoint JSON:

| Endpoint | Descrizione |
| --- | --- |
| `GET /api/status` | Stato corrente, ultimo controllo, strategia, clima e avvisi. |
| `GET /api/summary` | Riepilogo di oggi: accensioni, secondi totali, media, stato attuale. |
| `GET /api/events?limit=100` | Ultimi eventi di accensione. |
| `GET /api/samples?limit=100` | Ultimi campionamenti climatici. |
| `GET /api/history?period=day` | Serie aggregata per i grafici. Periodi: `hour`, `day`, `week`, `month`, `year`. |
| `GET /api/daily?days=14` | Aggregazione giornaliera classica (1-90 giorni). |
| `GET /api/diagnostics` | Dati diagnostici sui campi Vaillant rilevati. |
| `GET /api/health` | Healthcheck usato anche da Docker. |

Esempio:

```bash
curl "http://localhost:8080/api/history?period=week"
```

## Dati e persistenza

- Database SQLite: `./data/vaillant.db` sul host, `/data/vaillant.db` nel container.
- Tabelle principali: `events`, `state`, `samples`, `metadata`.
- Lo schema viene creato automaticamente al primo avvio e migrato in modo automatico se necessario.
- `./data` e `.env` sono esclusi da Git.

Per azzerare completamente lo storico:

```bash
./stop.sh
rm -f data/vaillant.db data/vaillant.db-wal data/vaillant.db-shm
./start.sh
```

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
├── data/                # Database persistente (runtime)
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
- Controlla `/api/diagnostics` per vedere strategia e campi rilevati.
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
- Il container gira come utente non-root, con `no-new-privileges` e tutte le capabilities rimosse.

## Limiti

- Lo storico non è retroattivo: dipende da quando l'applicazione è in esecuzione.
- La precisione delle durate è limitata da `POLL_INTERVAL`.
- Il rilevamento derivato può sovrastimare o sottostimare le accensioni reali.
- L'API myVAILLANT può avere limiti di frequenza: non impostare intervalli troppo bassi.
