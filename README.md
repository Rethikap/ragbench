# RAGBench

[![Evals](https://github.com/Rethikap/ragbench/actions/workflows/evals.yml/badge.svg)](https://github.com/Rethikap/ragbench/actions/workflows/evals.yml)

**Which RAG design choices actually matter for question answering over scientific papers?**

RAGBench is the experiment behind my MSc thesis at ECE Paris. It compares two chunking strategies, two embedding models, and reranking on or off, in all 8 combinations, on 100 open-access Alzheimer's biomarker papers. Every configuration gets the same 2,000-token context budget, so no setup wins just by showing the model more text.

## Results in brief

- **Reranking was the most promising change.** On average, it raised evidence coverage from 0.71 to 0.84 and correct answers from 64% to 76%.
- **The general-purpose embedder beat the scientific one.** BGE scored higher than SPECTER2 on both primary metrics.
- **Chunking made little difference** to the share of correct answers.
- **None of this is statistically conclusive.** With 20 questions, no primary effect stayed significant after Holm correction. Treat these as directions to test, not proof.

| Chunking | Embedding | Reranking | Evidence coverage | nDCG@10 | Correct answers |
|---|---|---|---:|---:|---:|
| fixed | BGE | off | 0.80 | 0.70 | 70% |
| fixed | BGE | on | 0.82 | 0.79 | **85%** |
| fixed | SPECTER2 | off | 0.60 | 0.55 | 50% |
| fixed | SPECTER2 | on | 0.72 | 0.69 | 70% |
| recursive | BGE | off | 0.75 | 0.63 | 70% |
| recursive | BGE | on | **0.95** | **0.86** | 80% |
| recursive | SPECTER2 | off | 0.70 | 0.55 | 65% |
| recursive | SPECTER2 | on | 0.85 | 0.77 | 70% |

*Evidence coverage is the share of the hand-verified evidence passage that reached the model's context.*

![Main effects with 95% bootstrap intervals](runs/562c4bb23747/figures/main_effects.png)

## How it works

| Stage | What it uses |
|---|---|
| Corpus | 100 CC-BY papers from PubMed Central, frozen by hash |
| Chunking | Fixed-size or recursive, 510-token target, no overlap |
| Embedding | `bge-base-en-v1.5` or SPECTER2, stored in ChromaDB |
| Reranking | None, or the `bge-reranker-base` cross-encoder over 30 candidates |
| Generation | Qwen2.5-7B-Instruct (AWQ) at temperature 0 |
| Judging | `gpt-oss-120b`, two passes over each of 160 answers |

## Follow-up: is keyword search enough?

The thesis compared two embedding models but never asked whether vectors were needed at all. `ragbench hybrid` runs dense search, BM25 keyword search, and both merged with reciprocal rank fusion, on the same frozen papers, questions and 2,000-token budget.

| Search | Chunking | Reranking | Evidence coverage | nDCG@10 | Median time per question |
|---|---|---|---:|---:|---:|
| Dense (BGE) | fixed | off | 0.80 | 0.70 | 57 ms |
| Dense (BGE) | fixed | on | 0.82 | 0.79 | 17.8 s |
| Dense (BGE) | recursive | off | 0.75 | 0.63 | 56 ms |
| Dense (BGE) | recursive | on | 0.95 | 0.86 | 19.0 s |
| **BM25** | fixed | off | **0.93** | **0.89** | **0.2 ms** |
| BM25 | fixed | on | 0.87 | 0.84 | 18.2 s |
| **BM25** | recursive | off | **0.95** | **0.86** | **0.3 ms** |
| BM25 | recursive | on | 0.95 | 0.86 | 20.3 s |
| Hybrid | fixed | off | 0.86 | 0.77 | 73 ms |
| Hybrid | fixed | on | 0.87 | 0.84 | 19.2 s |
| Hybrid | recursive | off | 0.90 | 0.78 | 86 ms |
| Hybrid | recursive | on | 0.95 | 0.86 | 19.1 s |

Times are search plus reranking on a laptop CPU. The thesis reranked on a GPU, which is far faster.

- **BM25 alone matched the best dense setup.** With recursive chunks both reach 0.95 coverage, but BM25 needs no model.
- **Merging helped dense search and did not improve BM25.** Hybrid beat dense by 0.065 coverage (95% CI +0.015 to +0.117), better on 5 questions and worse on none. It scored 0.031 below BM25 alone (95% CI -0.075 to +0.006).
- **Reranking did not help BM25.** With fixed chunks it lowered coverage from 0.93 to 0.87.
- **The dense arm reproduces the thesis run exactly,** with the same chunks in the same order for all 20 questions in all four setups.

Before reading too much into it:

- **None of these differences is significant** after correcting for six comparisons (smallest Holm p = 0.059). 20 questions is a small sample, and this study was added after the thesis results were known.
- **The questions favour keyword search.** They were drafted from the passages, and on average about half of each question's distinctive words appear verbatim in its evidence. Real users paraphrase more, so a paraphrased question set is the next test.

BM25 and fusion settings are textbook defaults, fixed in advance and not tuned. The study has its own config and output directory, so the thesis run is unchanged.

```bash
python -m ragbench.cli hybrid --config configs/base.yaml                             # all modes
python -m ragbench.cli hybrid --config configs/base.yaml --mode bm25 --rerank off    # no model needed
```

## Design decisions

1. **Fix the token budget, not the number of chunks.** Retrieving the same number of chunks would give larger chunks more context and confuse chunk size with context size.
2. **Use the same chunks for both embedding models.** Any difference then comes from the embedder alone.
3. **Choose the primary metrics in advance.** Evidence coverage and correct-answer rate are the primary metrics, and everything else is labelled exploratory.
4. **Treat the question as the unit of analysis.** Each test uses 20 paired differences, not 80 rows that repeat the same questions.
5. **Check the judge against a human.** I scored 40 answers by hand without seeing which configuration produced them. Agreement with the judge on the verdict was 92% (Cohen's kappa 0.88).

## How I used AI

I built this project with Claude as a coding assistant, and the commit history shows it: 33 of the 36 original commits list Claude as co-author.

- **Claude helped with** writing code and tests, and drafted the candidate questions.
- **I was responsible for** the research questions and the experimental design, and for checking the evaluation data. I verified all 20 final questions against their source papers. Of the 69 drafted questions, 49 were rejected.
- **The hybrid search follow-up** was also written with Claude, after the thesis.
- **The judge is a different model** from the generator, so no model graded its own answers.

## Limitations

- 20 questions is a small sample. A simulation based on these effects suggests a follow-up would need about 41 to 86 questions, depending on the factor, to detect them in evidence coverage with 80% power. With Holm correction, it would need about 62 to 141.
- One corpus, one topic and one generator model, so the results may not transfer to other fields.
- The judge scored completeness slightly higher than I did (4.38 against 4.12 out of 5).

## Run it

Requires Python 3.11 or 3.12.

```bash
git clone https://github.com/Rethikap/ragbench.git
cd ragbench
pip install -e ".[analysis,dev]"

# Run the offline tests
pytest

# Rebuild the judge report from the saved results, including the human check
python -m ragbench.cli report judge --config configs/base.yaml \
  --calibration runs/562c4bb23747/calibration_scores.csv

# Check the saved results against the baseline, as CI does
python -m ragbench.cli gate --config configs/base.yaml
```

Indexing, retrieval and generation need a GPU. The steps I used on Kaggle's free tier are in [docs/kaggle.md](docs/kaggle.md).

## Automated evaluation checks

GitHub Actions runs the tests and an evaluation gate on every push and pull request. The gate fails if:

- **The prompt or settings changed without new scores.** The prompt is part of the run id, so an edited prompt has no results until it is re-scored.
- **The saved results don't hold together.** Every answer must be judged twice, every judgement must match the answer it scored, and the published report must match the raw judgements.
- **Quality dropped.** No configuration may fall more than 0.10 in evidence coverage or correct-answer rate, or 0.25 in faithfulness, below the baseline run.

CI doesn't regenerate answers, because that needs a GPU. With 20 questions, the gate catches obvious breakage; it is not a significance test. The limits are in [configs/gate.yaml](configs/gate.yaml).

## Repository layout

| Path | Contents |
|---|---|
| `configs/` | Experiment settings, frozen corpus list and question set |
| `src/ragbench/` | Pipeline, judging and statistics code |
| `runs/562c4bb23747/` | Final results, reports and figures |
| `tests/` | Test suite |
| `CLAUDE.md` | Rules the AI assistant had to follow to keep the experiment valid |

## Author

**Rethika Pandiyan**, AI Engineer, Paris
[LinkedIn](https://www.linkedin.com/in/rethika-pandiyan-3572b2204) · [Portfolio](https://rethikap.github.io) · [GitHub](https://github.com/Rethikap)
