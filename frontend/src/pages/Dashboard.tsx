import { useNavigate } from 'react-router-dom';
import { useContracts } from '../context/ContractsContext';
import Icon from '../components/Icon';
import CoverageSummary from '../components/CoverageSummary';
import IssueCard from '../components/IssueCard';
import TrustScoreGauge from '../components/TrustScoreGauge';

export default function Dashboard() {
  const navigate = useNavigate();
  const { contracts, summary, score, previousScore, coverage } = useContracts();
  const issues = contracts.filter((contract) => contract.status !== 'pass').slice(0, 3);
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
          <span className="eyebrow">Documentation checks</span>
          <h1>Overview</h1>
          <p>
            These results cover only the checks DocProof generated for four supported
            categories. They are not a review of every statement in your documentation.
          </p>
        </div>
        <span className="verified-chip"><Icon name="shield" size={14} /> Rule-based · selected files</span>
      </div>

      <div className="dashboard-top-grid">
        <button className="panel score-panel" onClick={() => navigate('/trust-score')}>
          <div className="score-panel-copy">
            <span className="eyebrow">Documentation Trust Score</span>
            <h2>{scoreHeading}</h2>
            <p>
              A weighted summary of the checks DocProof generated. It does not grade
              the overall correctness or completeness of the documentation.
            </p>
            <span className="text-link">View score details <Icon name="arrow-right" size={14} /></span>
          </div>
          <TrustScoreGauge score={score} previous={previousScore} empty={noCheckableResults} />
        </button>

        <section className="panel metric-panel">
          <div className="metric-panel-header">
            <span className="eyebrow">Generated check results</span>
            <strong>
              {noCheckableResults
                ? 'No checkable results'
                : `${summary.total} generated check${summary.total === 1 ? '' : 's'}`}
            </strong>
          </div>
          <div className="metrics-row">
            <div><strong>{summary.passed}</strong><span>Passed</span></div>
            <div><strong>{summary.failed}</strong><span>Failed</span></div>
            <div><strong>{summary.warnings}</strong><span>Warnings</span></div>
          </div>
          <button className="text-button" onClick={() => navigate('/contracts')}>
            View all generated checks <Icon name="arrow-right" size={14} />
          </button>
        </section>
      </div>

      <CoverageSummary
        coverage={coverage}
        onSelectArea={(area) => navigate(`/contracts?area=${area}`)}
      />

      <section className="dashboard-section">
        <div className="section-heading-row">
          <div>
            <span className="eyebrow">Action required</span>
            <h2>Issues requiring attention</h2>
          </div>
          <button className="text-button" onClick={() => navigate('/issues')}>
            Open Issues & Fixes <Icon name="arrow-right" size={14} />
          </button>
        </div>
        {issues.length ? (
          <div className="issue-list">
            {issues.map((contract) => (
              <IssueCard
                key={contract.id}
                contract={contract}
                actionLabel="Review Issue"
                onAction={() => navigate(`/contracts/${contract.id}`)}
              />
            ))}
          </div>
        ) : noCheckableResults ? (
          <div className="panel success-state success-state-neutral">
            <span><Icon name="search" size={18} /></span>
            <div>
              <strong>No checkable results</strong>
              <p>
                DocProof did not generate any checks for the selected files in its
                supported categories. This is not a verification pass.
              </p>
            </div>
          </div>
        ) : (
          <div className="panel success-state">
            <span><Icon name="check" size={18} /></span>
            <div>
              <strong>No issues in generated checks</strong>
              <p>
                Every check DocProof generated passed. This does not confirm the rest
                of the documentation.
              </p>
            </div>
          </div>
        )}
      </section>
    </section>
  );
}
