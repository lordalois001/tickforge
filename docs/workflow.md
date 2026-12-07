# Workflow: so arbeitest du mit Claude Code

Praktische Schritt-für-Schritt-Anleitung wie eine Session aussieht. Lies einmal,
danach reicht das Cheat-Sheet am Ende.

## Einmal-Setup (nur beim ersten Mal)

```bash
# Repo lokal vorbereiten
cd ~/projects
unzip tickforge-scaffold.zip
mv repo tickforge
cd tickforge

# GitHub-Repo anlegen (privat)
gh repo create tickforge --private --source=. --remote=origin
git add .
git commit -m "chore: initial project scaffolding"
git push -u origin main

# Lokale Umgebung
./scripts/setup.sh        # uv sync, pre-commit, Docker, ...

# Erstes Issue für Phase 1a anlegen
gh issue create --title "[Phase 1a] DB-Schema mit Hypertable + Continuous Aggregates" \
  --label "task,phase-1" \
  --body "Akzeptanzkriterien siehe docs/roadmap.md Phase 1a"
```

## Eine typische Arbeits-Session

### 1. Session starten

```bash
cd ~/projects/tickforge
git pull                  # falls du an anderem Rechner gearbeitet hast
claude                    # Claude Code öffnen
```

### 2. Erster Prompt — Kontext aufbauen

Den ersten Prompt **immer** so anfangen (oder ähnlich):

> Lies progress.md, docs/roadmap.md und das aktuelle Issue.
> Mach mir kurz einen Status-Überblick: wo stehen wir, was war zuletzt,
> was ist als Nächstes geplant. Schlage einen konkreten nächsten Schritt
> vor — ich entscheide dann ob wir den nehmen.

Claude Code liest dann CLAUDE.md (automatisch), progress.md, roadmap, Issue,
macht `git status` und `git log`, und gibt dir eine Zusammenfassung.

### 3. Arbeit

Du gibst Anweisungen, Claude Code arbeitet, committet, pusht. Konkret:

> Lass uns mit dem nächsten Schritt anfangen: <was auch immer>.
> Schreibe Tests zuerst, dann Implementation. Kleine Commits.

Während der Arbeit kommt Claude Code immer wieder zu dir zurück mit Plan,
Code, Fragen. Du reviewst, sagst weiter / korrigierst.

### 4. Session beenden

**Bevor du Claude Code zumachst:**

> Wir machen Schluss für heute. Bitte:
> 1. Update progress.md mit dem heutigen Stand (erledigt, mitten drin, als Nächstes)
> 2. Commit & push progress.md
> 3. Gib mir eine 2-Zeilen-Zusammenfassung was wir gemacht haben

Damit ist alles persistiert. Du kannst den Mac zuklappen, Internet kann
sterben, Session kann crashen — der State ist auf GitHub.

### 5. Beim nächsten Mal

Genau dasselbe wieder ab Schritt 1. Claude Code findet seinen Stand.

---

## Was tun bei Crash / Verbindungsverlust mitten in der Arbeit

Wenn Claude Code mittendrin abbricht:

```bash
git status                # sehen was ungepusht oder uncommitted ist
git log --oneline -10     # was wurde committet?
```

Beim nächsten Start einfach normalen Session-Anfang machen (Schritt 2). Claude
Code wird die aktuelle Lage neu erfassen — auch ohne progress.md aktuell zu
haben, weil git die Wahrheit ist.

Falls uncommittete Änderungen da sind: anschauen, entweder ergänzen
oder verwerfen.

---

## Mehrere Sessions / mehrere Geräte

Da alles auf GitHub gespeichert ist, kannst du am Mac anfangen und am Windows-PC
weitermachen:

1. Am Mac am Ende der Session: progress.md + Code pushen
2. Am PC: `git pull`, `claude` öffnen, normaler Session-Start

Keine Konflikte solange du nicht parallel an beiden Geräten arbeitest.

---

## Issues vs. Roadmap vs. progress.md

Dreischichtiges System:

| Datei | Was steht drin | Wie oft ändert sich |
|---|---|---|
| `docs/roadmap.md` | Alle Phasen, alle großen Tasks | Selten — wenn ein Feature dazu kommt oder rausfliegt |
| GitHub Issues | Konkrete Arbeitspakete mit Akzeptanzkriterien | Pro Task einmal |
| `progress.md` | Aktueller Stand, was gerade dran ist | Jede Session |

Roadmap ist die "Landkarte", Issues sind "Reisepläne für einzelne Etappen",
progress.md ist "wo ich gerade stehe".

---

## Cheat Sheet

**Session anfangen:**
```
Lies progress.md, docs/roadmap.md, aktuelles Issue. Status-Überblick + Vorschlag nächster Schritt.
```

**Während der Arbeit:**
- Plan vorschlagen lassen vor großen Tasks
- Tests zuerst bei Backtest/Aggregator/ML
- Häufig committen, regelmäßig pushen

**Session beenden:**
```
Update progress.md, commit & push, kurze Zusammenfassung.
```

**Wenn was unklar ist:**
```
Schlag mir 2-3 Optionen vor mit Trade-offs, ich wähle.
```

**Wenn Claude Code Mist baut:**
- Letzten Commit anschauen: `git log --oneline -5`
- Revert: `git revert <hash>` (sicher) oder `git reset --hard <vorheriger-hash>` (gefährlich, nur wenn nicht gepusht)
- Claude Code sagen was schief lief und um Korrektur bitten

**Wenn der Branch zu groß wird:**
```
Lass uns PR öffnen, mergen, neuen Branch anfangen.
```

---

## Wichtige Erinnerung

`progress.md` ist nur sinnvoll wenn er gepflegt wird. Wenn Claude Code mal
vergisst ihn zu updaten: erinnere ihn am Ende der Session daran. Wenn das
Muster sich einschleift, kommt's automatisch.

Bei Streit Code vs. progress.md: **Code (git) gewinnt immer**. progress.md
ist Beschreibung, nicht Wahrheit. Im Zweifel ist `git log` die Realität.
