export default function ProgressIndicator({ progress }: { progress: number }) {
  return (
    <div className="progress-block" aria-label={`Verification ${progress}% complete`}>
      <div className="progress-copy"><span>{progress}% complete</span><strong>Running four supported rule-based categories</strong></div>
      <div className="progress-track"><span style={{ width: `${progress}%` }} /></div>
    </div>
  );
}
