# BounMCP

An MCP server for course planning at Boğaziçi University. A language model calls its tools, and the
answer is computed from the university's own data: schedules, quotas, prerequisites, curricula, the
HSS list and final exams.

CMPE 492 project, 2026/2027 Fall. Ahmet Akdağ and Mesut Melih Akpınar. Advisor: Can Özturan.

[Final report](report/Akdag_Ahmet_and_Akpinar_Mesut_Melih_FinalReport.pdf) ·
[Poster](poster/Akdag_Ahmet_and_Akpinar_Mesut_Melih_Poster.pdf) ·
[Demo video](https://youtu.be/Nv8QGeOa3HE)

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/melihakpinar/BounMCP.git
cd BounMCP
uv sync
```

## Fill the database

The database is not in the repository. The ingest reads the public registration pages, at most one
request per second, and writes `data/boun.sqlite`.

```bash
uv run bounmcp-ingest schedule --term 2026/2027-1 --quotas --prereqs
uv run bounmcp-ingest catalog
uv run bounmcp-ingest exams
uv run bounmcp-ingest hss --pdf "path/to/HSS Courses - Full List.pdf"
```

## Run

```bash
uv run bounmcp                            # stdio, for a local MCP client
uv sync --extra http
uv run python -m bounmcp.server http      # HTTP service on port 8000
```

`BOUNMCP_DB` sets the database path (default `data/boun.sqlite`).

## Connect an MCP client

Start the client inside the project folder (it reads `.mcp.json`), or add this to its configuration:

```json
{
  "mcpServers": {
    "bounmcp": {
      "command": "uv",
      "args": ["--directory", "/path/to/BounMCP", "run", "bounmcp"]
    }
  }
}
```

Then ask, for example: "I have to take CMPE443, CMPE481 and CMPE344, and I need an HSS elective. What fits?"

## Tests

```bash
uv run pytest
```

179 tests, offline, about two seconds.

## More

- `TOOLS.MD`: data sources and the 19 read-only tools.
- `eval/`: the 50 evaluation questions, the harness and the results.
- All tools are read-only and no student data is stored. Curricula cover Computer Engineering only;
  quotas are a snapshot from the day of the ingest.
