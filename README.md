# BounMCP

A Model Context Protocol (MCP) server for course planning at Boğaziçi University.

A student asks a question in plain language. A language model calls BounMCP's tools, and the answer is
computed from the university's own data: course schedules, quotas, prerequisites, curricula, the HSS
elective list and final exam schedules.

CMPE 492 graduation project, 2026/2027 Fall.
Ahmet Akdağ and Mesut Melih Akpınar. Advisor: Can Özturan.

- Final report: [`report/Akdag_Ahmet_and_Akpinar_Mesut_Melih_FinalReport.pdf`](report/Akdag_Ahmet_and_Akpinar_Mesut_Melih_FinalReport.pdf)
- Poster: [`poster/Akdag_Ahmet_and_Akpinar_Mesut_Melih_Poster.pdf`](poster/Akdag_Ahmet_and_Akpinar_Mesut_Melih_Poster.pdf)
- Demonstration video: https://youtu.be/Nv8QGeOa3HE

## How it works

1. **Ingest.** A command-line job reads the public pages of `registration.bogazici.edu.tr` once, at most
   one request per second, and stores the result in a local SQLite database. It stops if the site
   blocks it.
2. **Serve.** The MCP server answers from that database only. It never contacts the university site
   while answering.
3. **Ask.** Any MCP client (the language model) calls the tools. Code does the exact work: time
   conflicts, lab group choice, prerequisite checks and quotas.

All tools are read-only. BounMCP stores no student data. The registration system remains the
authority; quotas are a dated snapshot.

## Requirements

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
git clone https://github.com/melihakpinar/BounMCP.git
cd BounMCP
uv sync
```

## Fill the database

The database is not in the repository. Build it with the ingest command. It writes to
`data/boun.sqlite` and keeps the raw pages it read.

```bash
# Sections, meetings, quotas and prerequisites of one term
uv run bounmcp-ingest schedule --term 2026/2027-1 --quotas --prereqs

# Course catalog
uv run bounmcp-ingest catalog

# Final and excuse exam schedules of the current term (run it after `schedule`)
uv run bounmcp-ingest exams

# HSS elective list, from the PDF the university publishes
uv run bounmcp-ingest hss --pdf "path/to/HSS Courses - Full List.pdf"
```

Useful options:

| Option | Meaning |
|---|---|
| `--db PATH` | SQLite file to write (default `data/boun.sqlite`) |
| `--interval SECONDS` | Wait between requests (default 1.0) |
| `schedule --depts CMPE,EE` | Read only some departments |

Repeat `schedule` with another `--term` to add earlier terms. A full term with quotas and
prerequisites takes a few thousand requests, so it runs for about an hour or more.

## Run the server

Local use, over stdio (what an MCP client starts for you):

```bash
uv run bounmcp
```

As an HTTP service:

```bash
uv sync --extra http
uv run python -m bounmcp.server http
```

Environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `BOUNMCP_DB` | Path of the SQLite database | `data/boun.sqlite` |
| `PORT` | Port of the HTTP service | `8000` |
| `BOUNMCP_ALLOWED_HOSTS` | Comma-separated host names the HTTP service accepts | `localhost,127.0.0.1` |

## Connect an MCP client

The repository has a `.mcp.json` that works when the client is started inside the project folder.
For a client started elsewhere, use absolute paths:

```json
{
  "mcpServers": {
    "bounmcp": {
      "command": "uv",
      "args": ["--directory", "/path/to/BounMCP", "run", "bounmcp"],
      "env": { "BOUNMCP_DB": "/path/to/BounMCP/data/boun.sqlite" }
    }
  }
}
```

Example questions:

- "I have to take CMPE443, CMPE481 and CMPE344, and I need an HSS elective. What fits?"
- "I passed MATH101 and MATH201. Can I take MATH202?"
- "Do CMPE344.01 and CMPE462.01 conflict?"

## Tools

| Tool | What it does |
|---|---|
| `boun_list_departments` | List departments |
| `boun_search_courses` | Search courses by code or name, in Turkish or English |
| `boun_get_course_details` | Sections, instructors, meeting times and rooms of a course |
| `boun_get_ects_catalog` | Catalog entries with credits and ECTS |
| `boun_get_instructor_info` | Courses an instructor teaches |
| `boun_get_course_offering_history` | Terms in which a course was offered, and by whom |
| `boun_check_schedule_conflicts` | Conflict hours between sections, with the best lab groups |
| `boun_find_alternative_sections` | Other sections of a course that fit a schedule |
| `boun_check_prerequisites` | Prerequisites of a course, checked against passed courses |
| `boun_get_course_quota` | Departmental quotas and restrictions of a section |
| `boun_get_curriculum` | A curriculum by semester (CMPE 2025 and pre-2025) |
| `boun_get_remaining_courses` | Courses still required, given the passed courses |
| `boun_get_elective_options` | Electives of a pool that fit the current sections |
| `boun_plan_semester` | A weekly plan for a list of courses and elective pools |
| `boun_get_final_exam` | Final exam date, time and rooms of a course |
| `boun_get_my_exam_calendar` | Exam calendar for a list of sections, with clashes |
| `boun_get_excuse_exams` | Excuse exam schedule |
| `boun_get_room_schedule` | Weekly schedule of a classroom |
| `boun_find_empty_room` | Classrooms free in a given time range |

`TOOLS.MD` describes the data sources and the full tool catalogue.

## Tests

```bash
uv run pytest
```

The suite has 179 tests and runs offline in about two seconds. It uses pages saved from the live
site as fixtures.

## Evaluation

`eval/` holds 50 course planning questions in Turkish and English, the answer key and the results.
The same model was asked in three setups: with BounMCP, with web search instead, and with no tools.

```bash
uv run python eval/questions.py                                   # writes questions.json and answer_key.csv
uv run python eval/run.py --condition with --model claude-sonnet-5-5
uv run python eval/score.py eval/results/*.jsonl
```

| Setup | Correct | "I don't know" | Wrong | Median time per answer |
|---|---|---|---|---|
| With BounMCP | 50 | 0 | 0 | 4.3 s |
| Web search instead | 45 | 2 | 3 | 24.5 s |
| No tools | 5 | 43 | 2 | – |

Chapter 8 of the final report explains the method and its limits.

## Repository layout

| Path | Contents |
|---|---|
| `src/bounmcp/ingest/` | Page parsers, the polite HTTP client and the ingest command |
| `src/bounmcp/` | Database layer, schedule and curriculum logic, the MCP server and its tools |
| `src/bounmcp/curricula/` | The two Computer Engineering curricula as data |
| `tests/` | Tests and fixtures |
| `eval/` | Evaluation questions, harness and results |
| `report/`, `poster/` | Final report, midterm report and poster with their sources |

## Limits

- Curricula cover Computer Engineering only.
- Quotas are a snapshot from the day of the ingest.
- The final exam schedule is available for the current term only.
