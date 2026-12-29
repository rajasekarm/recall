"""Measures search on public question sets, so that Recall can be compared with other tools.

    uv run --with pyarrow python evals/public.py [hotpot] [locomo] [longmemeval] [--save]

Run it before and after you change how Recall searches. It shows what changed since the scores in
evals/public.json, and --save writes the new ones there, to commit with the change. Without names
it runs the first two sets, which takes 3 minutes the first time and about one after that.

The first two repeat a comparison that agentmemory published on 15 December 2026, with the same
questions, texts and scoring: https://www.agent-memory.dev/benchmarks. Its SQLite baseline is run
here too. It should give the published numbers, which shows that this is the same test.

- HotpotQA: 200 questions, each about two of ten Wikipedia articles, cut into passages.
- LoCoMo: 1,531 questions about ten long made-up conversations between two people.
- LongMemEval-S: 470 questions, each about some of 48 chats with an assistant.

These hold no task records or facts, so this measures how well search ranks texts, not whether an
assistant saves the right thing or uses what it finds. Passages and lines of a conversation are
searched like facts, though some are longer than a fact may be, and whole chats like tasks.

It downloads the questions to ~/.cache/recall-evals and never opens your own records. LongMemEval is
280 MB, and takes an hour the first time, because 22,000 chats go through the search model. The
vectors are kept until src/recall/embedding.py changes. If you stop it, it goes on from there.
"""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from search import install_model

from recall import embedding, facts, history
from recall import search as searching
from recall.store import Location, RecallError, Store

SAVED = Path(__file__).with_suffix(".json")
CACHE = Path.home() / ".cache" / "recall-evals"
HUGGING_FACE = "https://huggingface.co"
# Address and checksum. All are fixed versions, so a later run asks the same questions.
FILES = {
    "hotpot.parquet": (
        f"{HUGGING_FACE}/datasets/hotpotqa/hotpot_qa/resolve/"
        "1908d6afbbead072334abe2965f91bd2709910ab/distractor/validation-00000-of-00001.parquet",
        "c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6",
    ),
    "locomo.json": (
        "https://raw.githubusercontent.com/snap-research/locomo/"
        "cbfbc1dba6bc53d00625212a0f22d55ffee7c1fc/data/locomo10.json",
        "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4",
    ),
    "longmemeval.json": (
        f"{HUGGING_FACE}/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
        "98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json",
        "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442",
    ),
    # Only used to count tokens.
    "qwen3-tokenizer.json": (
        f"{HUGGING_FACE}/Qwen/Qwen3-0.6B/resolve/"
        "c1899de289a04d12100db370d81485cdf75e47ca/tokenizer.json",
        "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4",
    ),
}
# Checksums of the prepared questions, from agentmemory's scripts/benchmark-hotpot.ts and
# benchmark-passages.ts. If these fit, both tests use the same texts and the same right answers.
SAME_HOTPOT = "ca689cf286f864e9751e32a527474573e2f96c1d77e9470f821c340e7b9c272c"
SAME_LOCOMO = "9f710ea4345813015ed84db1fba326e0984a05f95fd7b2b9d1576dae9d99af67"

MOST_RESULTS = 100
BUDGETS = (400, 1200)

# Texts and a question, to texts with the best first.
Search = Callable[[list[str], str], list[str]]
# The texts to search in, and the questions about them, each with the texts that it needs.
Case = tuple[list[str], list[tuple[str, list[str]]]]
# How many questions went well, for each set, search and column.
Scores = dict[str, dict[str, dict[str, int]]]


def main() -> None:
    chosen = [name for name in sys.argv[1:] if name != "--save"] or ["hotpot", "locomo"]
    if unknown := set(chosen) - {"hotpot", "locomo", "longmemeval"}:
        sys.exit(f"There is no {', '.join(unknown)}. See the top of evals/public.py.")
    saved: Scores = json.loads(SAVED.read_text()) if SAVED.exists() else {}
    with tempfile.TemporaryDirectory() as home:
        install_model(home)
        with patch.object(embedding.Embedder, "embed", remembered_vectors()):
            if "hotpot" in chosen:
                compare(saved, "HotpotQA", hotpot(), score_passages, sqlite_search, recall_facts)
            if "locomo" in chosen:
                compare(saved, "LoCoMo", locomo(), score_passages, sqlite_search, recall_facts)
            if "longmemeval" in chosen:
                rows = longmemeval()
                compare(saved, "LongMemEval-S", rows, score_chats, sqlite_chats, recall_tasks)
    if "--save" in sys.argv:
        SAVED.write_text(json.dumps(saved, indent=2) + "\n")


def compare(
    saved: Scores, name: str, cases: list, score: Callable, sqlite: Callable, recall: Callable
) -> None:
    """Print a table with what changed since the saved scores, and put the new ones in `saved`."""
    before = saved.get(name, {})
    saved[name] = {}
    print(f"\n{name}: questions with all their evidence in the results, and the change")
    for number, (title, search) in enumerate(
        [
            ("SQLite word search", sqlite),
            ("Recall without its model", recall),
            ("Recall", recall),
        ]
    ):
        if number == 1:
            with patch.object(embedding, "load", side_effect=RecallError("no model")):
                scores, count = score(search, cases)
        else:
            scores, count = score(search, cases)
        if number == 0:
            print(f"{f'of {count}':26}" + "".join(f"{column:>22}" for column in scores))
        cells = []
        for column, hits in scores.items():
            old = before.get(title, {}).get(column)
            change = "" if old is None else f" {hits - old:+d}"
            cells.append(f"{hits} ({hits / count:.1%}){change}")
        print(f"{title:26}" + "".join(f"{cell:>22}" for cell in cells), flush=True)
        saved[name][title] = scores


# HotpotQA and LoCoMo: is all the evidence in what an assistant would read?


def score_passages(search: Search, cases: list[Case]) -> tuple[dict[str, int], int]:
    covered = [0, 0, 0]
    count = 0
    for texts, questions in cases:
        for question, needed in questions:
            found = search(texts, question)[:MOST_RESULTS]
            covered = [a + b for a, b in zip(covered, coverage(found, needed), strict=True)]
            count += 1
    columns = ("first 5", "400 tokens", "1200 tokens")
    return dict(zip(columns, covered, strict=True)), count


def recall_facts(texts: list[str], question: str) -> list[str]:
    """The order in which `search_facts` ranks them."""
    with Store() as store:
        numbered = {number: searching.Text(text) for number, text in enumerate(texts)}
        ranking = searching.among(store, numbered, question, facts._COMMON)
    return [texts[number] for number in ranking.matches + ranking.others]


def sqlite_search(texts: list[str], question: str) -> list[str]:
    """What you get from SQLite alone: any shared word counts."""
    words = re.findall(r"[^\W_]+", question)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='porter unicode61')")
        db.executemany("INSERT INTO docs VALUES (?)", [(text,) for text in texts])
        rows = db.execute(
            "SELECT body FROM docs WHERE docs MATCH ? ORDER BY rank, rowid LIMIT ?",
            (" OR ".join(f'"{word}"' for word in words), MOST_RESULTS),
        )
        return [row[0] for row in rows]


def coverage(found: list[str], needed: list[str]) -> tuple[bool, ...]:
    """Whether every needed text is there in full, in the first five and within each budget."""
    needed = [one_line(text) for text in needed]

    def covers(text: str) -> bool:
        text = one_line(text)
        return all(each in text for each in needed)

    full = "\n".join(found)
    return covers("\n".join(found[:5])), *(covers(first_tokens(full, most)) for most in BUDGETS)


def first_tokens(text: str, most: int) -> str:
    tokens = tokenizer().encode(text, add_special_tokens=False).ids
    if len(tokens) <= most:
        return text
    start = tokenizer().decode(tokens[:most])
    # One character can be several tokens. Do not count half of one.
    while not text.startswith(start):
        start = start[:-1]
    return start


def tokenizer():
    if not _tokenizer:
        from tokenizers import Tokenizer

        _tokenizer.append(Tokenizer.from_file(str(download("qwen3-tokenizer.json"))).compile())
    return _tokenizer[0]


_tokenizer = []


def one_line(text: str) -> str:
    return " ".join(text.split())


def hotpot() -> list[Case]:
    try:
        from pyarrow import parquet
    except ImportError:
        sys.exit("HotpotQA needs pyarrow: uv run --with pyarrow python evals/public.py")
    rows = parquet.read_table(download("hotpot.parquet")).slice(0, 200).to_pylist()
    prepared = []
    for row in rows:
        articles = dict(zip(row["context"]["title"], row["context"]["sentences"], strict=True))
        order = sorted(articles, key=lambda title: checksum("freeze:" + title))
        texts = [part for title in order for part in passages([title + "\n", *articles[title]])]
        needed = row["supporting_facts"]
        evidence = [
            articles[title][number].strip()
            for title, number in zip(needed["title"], needed["sent_id"], strict=True)
        ]
        prepared.append([row["id"], row["question"].strip(), texts, evidence])
    check("HotpotQA", prepared, SAME_HOTPOT)
    return [(texts, [(question, evidence)]) for _, question, texts, evidence in prepared]


def passages(lines: Iterable[str], most: int = 900) -> list[str]:
    """Whole sentences of an article, up to `most` characters together."""
    parts, current = [], ""
    for line in lines:
        if current and len(current) + len(line) > most:
            parts.append(current.strip())
            current = ""
        while len(line) > most:
            space = line.rfind(" ", 0, most)
            end = space if space > most / 2 else most
            parts.append(line[:end].strip())
            line = line[end:]
        current += line
    return [part for part in [*parts, current.strip()] if part]


def locomo() -> list[Case]:
    prepared = []
    for sample in json.loads(download("locomo.json").read_text()):
        talk = sample["conversation"]
        lines, sessions = {}, []
        for key, turns in talk.items():
            if not re.fullmatch(r"session_\d+", key) or not turns:
                continue
            when = milliseconds(talk[f"{key}_date_time"])
            messages = []
            for turn in turns:
                text = f"{turn['speaker']}: {turn['text']}"
                if turn.get("blip_caption"):
                    text += f" [shares an image: {turn['blip_caption']}]"
                lines[turn["dia_id"]] = text
                role = "user" if turn["speaker"] == talk["speaker_a"] else "assistant"
                messages.append({"content": text, "role": role, "timestamp": when})
            sessions.append([key, messages])
        questions = []
        for number, asked in enumerate(sample["qa"]):
            needed = " ".join(asked.get("evidence", []))
            needed = list(dict.fromkeys(re.findall(r"[^\s;,]+", needed)))
            # Category 5 has no answer, and a few questions point to lines that do not exist.
            if asked["category"] != 5 and needed and all(each in lines for each in needed):
                name = f"{sample['sample_id']}:{number}"
                questions.append([name, asked["question"].strip(), [lines[i] for i in needed]])
        prepared.append([sample["sample_id"], sessions, questions])
    check("LoCoMo", prepared, SAME_LOCOMO)
    return [
        (
            [message["content"] for _, messages in sessions for message in messages],
            [(question, needed) for _, question, needed in questions],
        )
        for _, sessions, questions in prepared
    ]


def milliseconds(date: str) -> int:
    from datetime import UTC, datetime

    parsed = datetime.strptime(date, "%I:%M %p on %d %B, %Y").replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


# LongMemEval: are the right chats among the five that `search_history` gives?


def score_chats(search: Callable, rows: list[dict]) -> tuple[dict[str, int], int]:
    every = some = 0
    for row in rows:
        found = set(search(row["chats"], row["question"]))
        every += row["needed"] <= found
        some += bool(row["needed"] & found)
    return {"first 5": every, "at least one": some}, len(rows)


def recall_tasks(chats: dict[str, tuple[str, str]], question: str) -> list[str]:
    """What `search_history` finds if each chat is a finished task."""
    # A new file each time, so that nothing from an earlier question is in the word index.
    with tempfile.TemporaryDirectory() as folder, Store(Path(folder) / "recall.db") as store:
        names = {}
        for name, (title, text) in chats.items():
            task = store.create_task(
                Location("chats", "chats", None), "codex", title=title, goal=text, status="done"
            )
            names[task.id] = name
        matches, others = history.find(store, "chats", question)
        return [names[task.id] for task in matches + others]


def sqlite_chats(chats: dict[str, tuple[str, str]], question: str) -> list[str]:
    by_text = {f"{title}\n{text}": name for name, (title, text) in chats.items()}
    return [by_text[text] for text in sqlite_search(list(by_text), question)[:5]]


def longmemeval() -> list[dict]:
    rows = []
    for row in json.loads(download("longmemeval.json").read_text()):
        if row["question_id"].endswith("_abs"):  # It has no answer.
            continue
        chats: dict[str, tuple[str, str]] = {}
        for name, date, turns in zip(
            row["haystack_session_ids"], row["haystack_dates"], row["haystack_sessions"],
            strict=True,
        ):  # fmt: skip
            text = "\n\n".join(f"[{turn['role']}] {turn['content']}" for turn in turns)
            if name in chats:  # The same chat on a second date.
                first, known = chats[name]
                chats[name] = (first, f"[Additional source session date: {date}]\n{known}")
            else:
                chats[name] = (f"[Source session date: {date}]", text)
        rows.append(
            {
                "kind": row["question_type"],
                "question": row["question"].strip(),
                "needed": set(row["answer_session_ids"]),
                "chats": chats,
            }
        )
    return rows


def remembered_vectors() -> Callable[[embedding.Embedder, str], bytes]:
    """`Embedder.embed`, but it keeps every vector on disk for the next run."""
    CACHE.mkdir(parents=True, exist_ok=True)
    # Any change to the model or how it is used starts a new file.
    db = sqlite3.connect(
        CACHE / f"vectors-{checksum(Path(embedding.__file__).read_text())[:12]}.db"
    )
    db.execute("CREATE TABLE IF NOT EXISTS vectors (text TEXT PRIMARY KEY, vector BLOB)")
    embed = embedding.Embedder.embed
    made = 0

    def remembered(self: embedding.Embedder, text: str) -> bytes:
        nonlocal made
        key = checksum(text)
        if row := db.execute("SELECT vector FROM vectors WHERE text = ?", (key,)).fetchone():
            return row[0]
        vector = embed(self, text)
        db.execute("INSERT OR REPLACE INTO vectors VALUES (?, ?)", (key, vector))
        db.commit()
        made += 1
        if made % 1000 == 0:
            print(f"  {made} texts through the search model", file=sys.stderr, flush=True)
        return vector

    return remembered


def check(name: str, prepared: list, expected: str) -> None:
    found = checksum(json.dumps(prepared, ensure_ascii=False, separators=(",", ":")))
    if found != expected:
        sys.exit(f"{name}: the questions or texts differ from the published test")


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def download(name: str) -> Path:
    path = CACHE / name
    if path.exists():
        return path
    address, expected = FILES[name]
    CACHE.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{name}.partial")
    subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(partial), address], check=True)
    if hashlib.sha256(partial.read_bytes()).hexdigest() != expected:
        sys.exit(f"{name} is not the expected file")
    os.replace(partial, path)
    return path


if __name__ == "__main__":
    main()
