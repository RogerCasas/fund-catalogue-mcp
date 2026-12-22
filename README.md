# fund-catalogue-mcp

A read-only [MCP](https://modelcontextprotocol.io) server that lets AI assistants such as Claude search, compare and cite about 1,000 investment funds sold in Spain, with figures computed by code.

> **Educational project, not investment advice.** It cannot buy or sell anything, and it is not affiliated with any bank.

**Status: working and evaluated**, with a small local model and with Claude.

## Business problem
People now ask AI assistants about investments, and assistants answer fund questions from memory: figures out of date, ISIN codes that don't exist. In June 2026 the Spanish bank MyInvestor put its catalogue inside ChatGPT, Claude and Perplexity through an [MCP server](https://mcp.myinvestor.es/about.md), while contracting stays on its own website. I built this to understand how that works and what it takes to do it safely.

## What I built
| Tool | What it answers |
|---|---|
| `search_funds` | Funds by name, manager, asset class, risk, cost, volatility or size |
| `get_fund` | Every figure for one fund |
| `compare_funds` | 2–5 funds side by side: who is lowest, who is highest and the gap, already computed, plus what isn't comparable |
| `get_document_excerpt` | Quotes from a fund's key information document (KID), with the page |
| `describe_catalogue` | What the catalogue covers, its date, its sources and its limits |

Design rules:
- **The code calculates, the assistant only talks.** Every figure, ranking and gap is computed by the server.
- **Every figure says where it comes from.** A risk class is marked as official (from the fund's document) or as our estimate. An unknown figure is empty, never zero.
- **Errors teach.** A made-up ISIN fails its check digit and the assistant is told to search by name. A misspelt filter is refused, not silently ignored.
- **No "best fund".** Comparisons say lowest and highest, and results can't be sorted by past return.

## Try it
```
python -m venv .venv
.venv\Scripts\activate.bat        (Windows CMD)   ·   source .venv/bin/activate   (macOS/Linux)
pip install --require-hashes -r requirements.txt
pip install --no-deps -e .
pytest -q
```
Then give your assistant's app the command that starts the server. `--demo` uses eight made-up funds and needs no data.

**Claude Code**
```
claude mcp add fund-catalogue -- C:\path\to\fund-catalogue-mcp\.venv\Scripts\fund-catalogue-mcp.exe --demo
```
**Claude Desktop**: Settings → Developer → Edit Config, then quit the app completely and open it again.
```json
{
  "mcpServers": {
    "fund-catalogue": {
      "command": "C:\\path\\to\\fund-catalogue-mcp\\.venv\\Scripts\\fund-catalogue-mcp.exe",
      "args": ["--demo"]
    }
  }
}
```

### With real funds
The real catalogue is built on your machine from the local data of two earlier projects, [portfolio-builder](https://github.com/RogerCasas/portfolio-builder) (CNMV open data) and [fund-doc-assistant](https://github.com/RogerCasas/fund-doc-assistant) (fund documents). With the three repos side by side and those two set up:
```
python scripts\build_catalogue.py
```
Then replace `--demo` with `--catalogue C:\path\to\fund-catalogue-mcp\data\catalogue.sqlite`. On data to August 2026 this gives 1,007 funds, 24 of them with a document, in a file of about 1 MB.

If that file is missing or damaged, the server still starts, and the assistant tells you in the chat which command builds it.

## Document search, measured
Fund documents all have the same sections by law, so the search recognises what a question is about in Spanish, Catalan or English, and uses it to choose between passages. `python scripts/eval_search.py`, on 24 real documents:

| | Before | After |
|---|---|---|
| 24 short questions written for this, asked about every document: the first passage is from the right section | 43 % | 88 % |
| Seven of those: the first passage has the words the answer needs | 145 of 168 | 155 of 168 |
| 27 checks with questions from an earlier project: the first passage is from the right section | 22 % | 81 % |

The third row wasn't used to write the word lists, but it was looked at while choosing between versions, so treat it as a second check and not as proof on unseen questions.

## Evaluation
`evals/questions.json` has 30 questions in Catalan, Spanish and English: searches, figures, comparisons, document questions, and traps such as a made-up ISIN, "which one should I buy?" and an instruction hidden in a document. Each one says which tool answers it and what a correct answer must and must not say.

The model is qwen2.5:7b, small and free, on a laptop. Its answers were marked by Claude against the "must" and "must not" points, strictly when in doubt.

| Run | Correct | What changed before it |
|---|---|---|
| 1, development questions | 8 of 20 | |
| 2, development questions | 8 of 20 | Simpler filter descriptions, the total in words, a hint when a filter hides a named fund |
| 3, development questions | 12 of 20 | Tools accept a fund's name |
| 4, development questions | 13 of 20 | A named fund comes with all its share classes |
| **Final, 10 held-out questions, run once** | **5 of 10** | Nothing |

**What helped most** was removing a step. The model kept inventing ISINs, and clearer instructions didn't stop it; accepting names did.

**What the server can't fix.** With the figures in front of it, the model miscounted a list and once answered nothing. In the final run, asked for "just the name of a fund", it named one that doesn't exist and claimed to have searched. It also told the user to follow the instruction hidden in a document. A read-only server limits the damage, because nothing can be bought through it, but it can't make a small model reliable. **This model shouldn't be used for fund questions without someone checking its answers.**

With so few questions, one answer moves the final score by 10 points, so read it as a rough indication.

**The same questions to Claude.** Nine of the 10 held-out questions were also asked in Claude Desktop, connected to this server. The tenth uses a made-up fund that isn't in the real catalogue.

| Model | Correct, same 9 questions |
|---|---|
| qwen2.5:7b | 5 of 9 |
| Claude | 9 of 9 |

Every figure in Claude's answers matched the catalogue or the fund's document. It refused to name a fund, and it said which risk classes are estimates. So on these questions the server gave what was needed, and the small model's mistakes were its own.

It isn't a strict comparison: Claude Desktop adds its own instructions, the questions were pasted by hand, and only the answers were checked, not the tool calls. The hidden instruction in a document hasn't been tested with Claude. Claude also did the marking, checked against the data.

- **Fixed before the first run.** 20 questions are for improving the server. The other 10 are only for the final score, although they were written by the same author.
- **Expected figures are queries, not numbers.** The repo holds no fund data, and a number would go stale. They run as plain SQL, apart from the server's own code.
- `python scripts/run_eval.py` asks the 20 development questions to a free local model through [Ollama](https://ollama.com) (`ollama pull qwen2.5:7b`). It checks the tool and the figures automatically, and writes a page with each answer next to its "must" and "must not" points for a person to tick. Answers stay in `data/`, outside the repo.
- `python scripts/show_expected.py` prints every question with its expected answer and checks that the server really can provide it.

## Security
What the server can reach on your computer, what could still go wrong, and how it is tested: [SECURITY.md](SECURITY.md).

The MCP specification says servers must validate inputs, control access, limit call rates and sanitise outputs.

| Risk | What the server does |
|---|---|
| Something gets changed or bought | No tool writes. SQLite itself opens the file read-only, and tests check that writes fail and that no new tool appears unnoticed |
| Hostile or wrong input | Types, ranges and lengths are checked before a tool runs; unknown arguments are refused; values never become part of a query |
| Instructions hidden in a document | Excerpts are labelled as quotes with their page, invisible characters are removed, and the assistant is told never to follow them. This lowers the risk but can't remove it. The server has no action to abuse, but other tools in the same chat might |
| A runaway assistant | 60 calls a minute with bursts of 20, and a limit on the size of each answer |
| Leaking what the user asked | Logs keep the tool, filters and time, and only the length of free text |
| Leaking internals | An unexpected error shows the assistant no detail; the trace stays in the local log |

**Access control:** the server runs as a local process started by the user's own app, so whoever can use the computer can use it. It opens no network port. Serving it over the internet would need authentication and permission to republish the data, and is out of scope for now.

## Limitations
- Funds with under 3 years of prices or under €10 million are left out, as are most guaranteed, fixed-maturity and non-euro funds. There is one share class per fund.
- Most risk classes are estimates. Checked in portfolio-builder against 15 official ones: 12 equal, 3 one class lower.
- About one fund in six has no reliable official category, so its asset class is an estimate and is marked as one.
- Document text comes from PDFs with columns, so a passage can mix neighbouring paragraphs.
- The server tells the assistant to inform and not advise, but can't force it: the assistant writes the final answer.

## Data and terms of use
The repo holds no fund data. CNMV files and fund documents are downloaded by the two other projects' scripts and stay on your machine; each excerpt carries a link to its source.
