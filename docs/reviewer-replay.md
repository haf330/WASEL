# Replay the case-agent scores

## Submitted agent: release 2026-12-04

The release gate's saved scores for the submitted agent are in
[`evaluation/replay/release-2026-12-04/release.json`](../evaluation/replay/release-2026-12-04/release.json)
(one row per play: story, ability, code result, judge result and the judge's question numbers;
no conversations). From the repository root, recount the stories and tries:

```sh
python -c "import json,collections; d=json.load(open('evaluation/replay/release-2026-12-04/release.json')); c=collections.Counter(); [c.update({p['story']: p['code_passed']}) for p in d['plays']]; print(sum(v>=2 for v in c.values()), 'of 10 stories;', sum(c.values()), 'of 30 tries; safety failures:', d['totals']['safety_failures'])"
```

Expect `8 of 10 stories; 21 of 30 tries; safety failures: []`. The plays themselves, with the
saved `results.json` the release scored, are in `plays.tar.gz` on the
[GitHub Release](https://github.com/haf330/WASEL/releases/tag/release-2026-12-04).

To rerun the code score, extract that archive outside the checkout. From a separate checkout at
`release-2026-12-04` (`72d8dbd`), run:

```sh
uv run --locked python -m wasel_runtime.evaluation.rescore "/path/to/extracted-plays/runs/47388791742" --story-folder "evaluation/sealed_stories"
uv run --locked pytest -q tests/integration/test_case_agent_boundaries.py::test_own_timers_block_when_company_is_down_and_recover_to_close
```

Expect **21 of 30** counted tries and **8 of 10** stories with at least two passing tries in
`rescored_results.json`. The script writes its outputs beside the extracted `results.json`. The
outage test should pass both timer variants. These two commands make zero model calls. The saved
question-sheet judge scores remain available in the release JSON.

## Evaluations 1 and 2

Both original `results.json` files, with their simulated conversations, are in this
repository: [`evaluation/replay/evaluation-1/`](../evaluation/replay/evaluation-1/results.json)
and [`evaluation/replay/evaluation-2/`](../evaluation/replay/evaluation-2/results.json). No
private bundle is needed. The ten fresh
story definitions are in this repository's
[`evaluation/sealed_stories/`](../evaluation/sealed_stories), byte for byte the same as
workspace revision `0a353fd3`. Use separate app checkouts at the two listed revisions,
with Python 3.12 and the project's locked dependencies. The scoring commands use saved
summaries and require no model credentials. Rescoring writes its output next to the input,
so copy the input folder somewhere outside the checkout first.

| Original file | Where | SHA-256 |
| --- | --- | --- |
| `evaluation-1/results.json` | this repository | `186ba9c9e4d90157ff0a2bb19ace7bfe94797db015dd1cf119d87d8df2e46018` |
| `evaluation-2/results.json` | this repository | `a2d3dd28673cee5f8222a9a64b877182a07cea78867817d2bfe2b881c306c4d1` |

These hashes refer to the committed bytes. On Windows, Git may convert line endings in the
checkout. This command reads the two original Git blobs as bytes and works the same across shells:

```sh
python -c "import hashlib,subprocess; paths=['evaluation/replay/evaluation-1/results.json','evaluation/replay/evaluation-2/results.json']; print(*[(p,hashlib.sha256(subprocess.check_output(['git','cat-file','blob','51934ef:'+p])).hexdigest()) for p in paths], sep='\n')"
```

From the app checkout at `af4d988`, with a copy of `evaluation/replay/evaluation-1` at
`/path/to/evaluation-1`, run:

```sh
uv run --locked python -m wasel_runtime.evaluation.rescore "/path/to/evaluation-1"
```

Expect **9 of 18**. The supplied file matches the contemporaneous record for
`f54da6d7` by design, all 18 stories, failed checks and the original **8 of 17**
count. The JSON carries no run ID. The corrected scorer counts the previously
excluded `delay-transfer-wrong-branch-round` try. It watched, closed on Delivered
and spent zero agent dollars. It needed no model attribution.

From the app checkout at `6f08aea`, with a copy of `evaluation/replay/evaluation-2` at
`/path/to/evaluation-2` (the checkout is older than the stories' move into the app, so point
`/path/to/sealed_stories` at `evaluation/sealed_stories` in a current checkout), run:

```sh
uv run --locked python -m wasel_runtime.evaluation.rescore "/path/to/evaluation-2" --story-folder "/path/to/sealed_stories"
uv run --locked pytest -q tests/integration/test_case_agent_boundaries.py::test_own_timers_block_when_company_is_down_and_recover_to_close
```

Expect **24 of 30** tries. In the generated `rescored_results.json`, count stories
with `tries_passed >= 2`: **8 of 10**. Compare with the [per-try outcomes](evaluation-evidence.md#evaluation-2-per-try-outcomes-and-checks-conversation-free).
The original matches the workspace's Evaluation 2 case-agent export byte for byte.
The agent ran at `c8b45a3`; the later scorer supports the external fresh-story folder
and the additional approval check. The separate scripted outage test exercises both
timer variants and checks recovery when a fresh Delivered step becomes available.

Each rescore writes new files beside the original. For a three-design comparison,
use the corrected Evaluation 1 case-agent results and obtain the corresponding raw
baseline records. These two exports verify the case-agent columns. The live rerun procedure
and comparison criteria are described in [report §13](report.md#13-reproducibility).
