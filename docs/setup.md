# Setup-Anleitung

Schritt-für-Schritt vom leeren Verzeichnis zum lauffähigen Setup.

## 1. GitHub-Repo anlegen

```bash
# Auf GitHub: neues privates Repo "tickforge" erstellen (ohne README/.gitignore)
gh repo create tickforge --private --description "Python backtesting platform"
```

## 2. Files in lokales Verzeichnis kopieren

Die generierten Files in ein leeres Verzeichnis legen, dann:

```bash
cd tickforge
git init
git branch -M main
git remote add origin git@github.com:DEIN-USER/tickforge.git
```

## 3. Tools installieren (falls noch nicht)

```bash
# uv (Mac)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Docker Desktop
# https://www.docker.com/products/docker-desktop/

# gh CLI
brew install gh
gh auth login
```

## 4. Setup-Skript laufen lassen

```bash
./scripts/setup.sh
```

Das macht: `uv sync`, pre-commit installieren, TimescaleDB starten.

## 5. .env befüllen

```bash
# API-Keys von dashboard.projectx.com holen und in .env eintragen
nano .env
```

## 6. Erster Commit

```bash
git add .
git commit -m "chore: initial project scaffolding"
git push -u origin main
```

## 7. Branch-Protection auf main setzen

```bash
gh api -X PUT repos/:owner/:repo/branches/main/protection \
  -f required_status_checks[strict]=true \
  -f required_status_checks[contexts][]='Lint & Type Check' \
  -f required_status_checks[contexts][]='Tests' \
  -f enforce_admins=false \
  -f required_pull_request_reviews[required_approving_review_count]=0 \
  -f restrictions=null
```

Oder via Web-UI: Settings → Branches → Add rule für `main` → Require status checks, Require PR before merge.

## 8. Erste Issues anlegen

Aus `docs/roadmap.md` die Phase-0- und Phase-1a-Punkte als GitHub-Issues anlegen.
Template: `.github/ISSUE_TEMPLATE/task.yml`.

## 9. Mit Claude Code loslegen

```bash
cd tickforge
claude
```

Claude Code liest `CLAUDE.md` automatisch. Erster Prompt für JEDE Session:

> Lies progress.md, docs/roadmap.md und das aktuelle Issue.
> Mach mir kurz einen Status-Überblick: wo stehen wir, was war zuletzt,
> was ist als Nächstes geplant. Schlage einen konkreten nächsten Schritt
> vor — ich entscheide dann ob wir den nehmen.

Für die allererste Session, wenn noch nichts gebaut ist, würde der Prompt sein:

> Lies CLAUDE.md, progress.md und docs/roadmap.md. Wir starten mit Phase 0:
> stelle sicher dass das Scaffold sauber durchläuft (uv sync, pre-commit,
> Docker-Compose up, CI grün). Dann beginnen wir Phase 1a (DB-Schema +
> Migration). Lege einen Feature-Branch an, schreibe Tests gegen das
> erwartete Schema, implementiere dann die Alembic-Migration. Conventional
> Commits, kleine Commits.

Komplette Workflow-Anleitung mit Best Practices: [`docs/workflow.md`](./workflow.md).
