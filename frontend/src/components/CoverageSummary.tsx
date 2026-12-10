import { AREA_LABELS } from '../constants';
import type {
  CoverageCategory,
  VerificationArea,
  VerificationCoverage,
} from '../types';

interface CoverageSummaryProps {
  coverage: VerificationCoverage;
  onSelectArea?: (area: VerificationArea) => void;
}

function categoryPercent(category: CoverageCategory): number {
  if (category.generated_results === 0) return 0;
  const points = category.passed + category.warnings * 0.5;
  return Math.round((points / category.generated_results) * 100);
}

function categorySummary(category: CoverageCategory): string {
  if (category.outcome === 'no_checkable_results') {
    return 'No checkable results — this is not a pass.';
  }

  if (category.outcome === 'all_generated_checks_passed') {
    return `${category.generated_results} generated check${category.generated_results === 1 ? '' : 's'}, all passed.`;
  }

  const details = [
    `${category.generated_results} generated`,
    `${category.failed} failed`,
    `${category.warnings} warning${category.warnings === 1 ? '' : 's'}`,
  ];

  return details.join(' · ');
}

export default function CoverageSummary({ coverage, onSelectArea }: CoverageSummaryProps) {
  return (
    <section className="dashboard-section">
      <div className="section-heading-row">
        <div>
          <span className="eyebrow">Scope & coverage</span>
          <h2>What DocProof checked</h2>
        </div>
        <span className="verified-chip">
          {coverage.generated_results === 0
            ? 'No checkable results'
            : `${coverage.generated_results} generated check${coverage.generated_results === 1 ? '' : 's'}`}
        </span>
      </div>

      <div className="panel coverage-scope">
        <div className="coverage-scope-copy">
          <strong>Four supported rule-based categories</strong>
          <p>
            DocProof ran the checks below against the selected documentation files.
            It does not read or verify every statement, example, or code block, and
            an empty category is not treated as a pass.
          </p>
        </div>
        <div className="coverage-scope-files">
          <span className="eyebrow">Selected documentation</span>
          {coverage.documentation_scope === 'repository_default' ? (
            <p>Repository default documentation discovery (no explicit files selected).</p>
          ) : coverage.documentation.length > 0 ? (
            <ul className="coverage-file-list">
              {coverage.documentation.map((file) => (
                <li key={file}><code>{file}</code></li>
              ))}
            </ul>
          ) : (
            <p>No documentation paths were recorded for this run.</p>
          )}
        </div>
      </div>

      <div className="coverage-grid">
        {coverage.categories.map((category) => {
          const empty = category.outcome === 'no_checkable_results';
          const content = (
            <>
              <div>
                <strong>{AREA_LABELS[category.area]}</strong>
                <span>{categorySummary(category)}</span>
              </div>
              <b className={empty ? 'coverage-empty-label' : undefined}>
                {empty ? '—' : `${categoryPercent(category)}%`}
              </b>
              <div className={`mini-progress${empty ? ' coverage-progress-empty' : ''}`}>
                <span style={{ width: `${empty ? 0 : categoryPercent(category)}%` }} />
              </div>
            </>
          );

          if (onSelectArea) {
            return (
              <button
                key={category.area}
                className={`panel coverage-card${empty ? ' coverage-card-empty' : ''}`}
                onClick={() => onSelectArea(category.area)}
              >
                {content}
              </button>
            );
          }

          return (
            <div
              key={category.area}
              className={`panel coverage-card${empty ? ' coverage-card-empty' : ''}`}
            >
              {content}
            </div>
          );
        })}
      </div>
    </section>
  );
}
