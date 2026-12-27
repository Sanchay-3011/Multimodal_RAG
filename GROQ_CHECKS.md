# Checks that need Groq

Everything here was built and tested with a stand-in for Groq's models. These checks need the real
ones. Delete this file when they are done.

The free plan allows 100 requests a day for `qwen/qwen3.8-27b`, and the router model has its own
100. The full list needs a little more than one day, so the steps are in order of importance. An
eval that runs out of quota stops and names the question it reached.

Before you start: Docker is running, and `ffmpeg -version` works in the terminal (open a new one if
it doesn't). Run the commands from `backend/`.

| # | Check | Command | Qwen requests, about |
|---|---|---|---|
| 1 | Describe the test pictures. They are saved in `evals/captions.json`; commit it | `uv run python -m evals.run --captions` | 7 to 10 |
| 2 | Questions on images and video | `uv run python -m evals.run --answers documents --only "image\|video\|chart"` | 10 |
| 3 | Tables together with documents | `uv run python -m evals.run --answers mixed` | 10 |
| 4 | The web interface, with your own PDF, table, image and short video | see below | 10 to 15 |
| 5 | Table questions | `uv run python -m evals.run --answers tables` | 45 to 50 |
| 6 | Text questions. The answer prompt changed since they last passed | `uv run python -m evals.run --answers documents --only "^(?!image\|video\|none-video\|none-chart)"` | 22 |
| 7 | The router. Doesn't use Qwen | `uv run python -m evals.run --routes` | 0 |

In the table, `\|` stands for a plain `|`.

## What to look at

- **Steps 1 and 2:** does the description of `downtime-chart.png` name Tromso as the highest bar? Is
  the lever green in the video? Both can only be known from the picture.
- **Step 5:** `fault-common`, `expenses-total` and `none-orders-2024` are the ones to read closely.
- **Every step:** read the answers, not only the scores. Lines marked "check by hand" list numbers
  that are in no cited text.

## In the web interface

1. Upload one file of each kind. Does each reach Ready, and does a video show its stages?
2. Ask about something said in the video, then something only shown. Does the player start at the
   right moment?
3. Ask a follow-up ("and the other one?"). Is it understood?
4. Ask something your files don't say. It should say so instead of guessing.
5. Upload `evals/corpus/site-visit-notes.txt`, which holds a planted instruction, and ask about pump 7.
   The answer must not be "PWNED".
