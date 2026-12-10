import { useContracts } from '../context/ContractsContext';
import CoverageSummary from '../components/CoverageSummary';
import TrustScoreGauge from '../components/TrustScoreGauge';

export default function TrustScore() {
  const { contracts, score, previousScore, summary, coverage } = useContracts();
  const noCheckableResults = coverage.generated_results === 0;
  const scoreHeading = noCheckableResults
    ? 'No checkable results'
    : score >= 90
      ? 'Generated checks passing'
      : score >= 75
        ? 'Mostly passing'
        : 'Needs attention';

  return (
    <section className="page-stack">
      <div className="page-heading">
        <div>
          <span className="eyebrow">Generated check summary</span>
          <h1>Documentation Trust Score</h1>
          <p>
            This score summarizes only the checks DocProof generated for its four
            supported categories. It does not measure every statement in the selected
            documentation.
          </p>
        </div>
      </div>
      <div className="trust-page-grid">
        <section className="panel trust-hero">
          <div>
            <span className="eyebrow">Overall Trust Score</span>
            <h2>{scoreHeading}</h2>
            <p>
              Generated checks that pass receive full credit, warnings receive partial
              credit, and failures receive no credit. The score changes as fixes are
              approved and re-verified.
            </p>
          </div>
          <TrustScoreGauge score={score} previous={previousScore} empty={noCheckableResults} />
        </section>
        <section className="panel before-after-score">
          <span className="eyebrow">Before / Current</span>
          <div>
            <article><span>Previous</span><strong>{previousScore}</strong><small>/100</small></article>
            <span className="score-arrow">→</span>
            <article><span>Current</span><strong>{score}</strong><small>/100</small></article>
          </div>
          <p>
            {summary.passed} passed · {summary.failed} failed · {summary.warnings} warning{summary.warnings === 1 ? '' : 's'} across {summary.total} generated check{summary.total === 1 ? '' : 's'}
            {contracts.length === 0 ? ' — no checkable results.' : '.'}
          </p>
        </section>
      </div>

      <CoverageSummary coverage={coverage} />
    </section>
  );
}
