import { useMemo, useState, type ChangeEvent, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  APP_TAGLINE,
  DEFAULT_DOCUMENTATION,
  DEMO_DOCUMENTATION,
  DEMO_REPOSITORY,
} from '../constants';
import { useContracts } from '../context/ContractsContext';
import Icon from '../components/Icon';

interface FormErrors {
  repository?: string;
  branch?: string;
  documentation?: string;
}

export default function ProjectSetup() {
  const navigate = useNavigate();
  const { project, setProject, useDemoProject, startVerification } = useContracts();
  const [repository, setRepository] = useState(project.repository);
  const [branch, setBranch] = useState(project.branch || 'main');
  const [documentationText, setDocumentationText] = useState(
    (project.documentation.length ? project.documentation : DEFAULT_DOCUMENTATION).join('\n'),
  );
  const [errors, setErrors] = useState<FormErrors>({});

  const documentation = useMemo(
    () => documentationText.split(/\r?\n/).map((path) => path.trim()).filter(Boolean),
    [documentationText],
  );
  const selectedText = `${documentation.length} file${documentation.length === 1 ? '' : 's'} selected`;

  function fillDemo() {
    useDemoProject();
    setRepository(DEMO_REPOSITORY);
    setBranch('main');
    setDocumentationText(DEMO_DOCUMENTATION.join('\n'));
    setErrors({});
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const nextErrors: FormErrors = {};
    if (!repository.trim()) nextErrors.repository = 'Enter a local directory path.';
    if (!branch.trim()) nextErrors.branch = 'Enter a branch label.';
    if (documentation.length === 0) nextErrors.documentation = 'Enter at least one documentation file path.';
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length) return;

    const selection = {
      repository: repository.trim(),
      branch: branch.trim(),
      documentation,
    };
    setProject(selection);
    startVerification(selection);
    navigate('/verify');
  }

  return (
    <main className="setup-page">
      <section className="setup-intro">
        <div className="setup-brand"><span className="brand-mark large"><Icon name="shield" size={21} /></span><span>DocProof</span></div>
        <h1>Your code has tests.<br />Your documentation should too.</h1>
        <p>Run rule-based checks on selected documentation files for runtime versions, commands, configuration, and API routes. DocProof reports the checks it generated and keeps fixes under human control.</p>
        <div className="setup-workflow" aria-label="DocProof workflow">
          <span>Understand</span><Icon name="arrow-right" size={13} /><span>Verify</span><Icon name="arrow-right" size={13} /><span>Prove</span><Icon name="arrow-right" size={13} /><span>Fix</span><Icon name="arrow-right" size={13} /><span>Verify Again</span>
        </div>
        <p className="setup-tagline">{APP_TAGLINE}</p>
      </section>

      <form className="setup-card" onSubmit={submit} noValidate>
        <div className="setup-card-heading"><div><span>Start verification</span><h2>Choose a local project</h2></div><span className="demo-chip">IBM Bob 2.0 Hackathon</span></div>

        <label className="field-group">
          <span>Local directory path</span>
          <div className={`input-shell${errors.repository ? ' error' : ''}`}><Icon name="folder" size={17} /><input value={repository} onChange={(event: ChangeEvent<HTMLInputElement>) => { setRepository(event.target.value); setErrors((current) => ({ ...current, repository: undefined })); }} placeholder="C:\\Users\\you\\projects\\my-app" /></div>
          <small className="field-help">The folder must be accessible to the DocProof backend. GitHub URLs are not supported.</small>
          {errors.repository && <small className="field-error">{errors.repository}</small>}
        </label>

        <label className="field-group">
          <span>Branch label (informational)</span>
          <div className={`input-shell${errors.branch ? ' error' : ''}`}><Icon name="branch" size={16} /><input value={branch} onChange={(event: ChangeEvent<HTMLInputElement>) => { setBranch(event.target.value); setErrors((current) => ({ ...current, branch: undefined })); }} placeholder="main" /></div>
          <small className="field-help">DocProof scans the files currently checked out; it does not switch branches.</small>
          {errors.branch && <small className="field-error">{errors.branch}</small>}
        </label>

        <fieldset className="doc-selector">
          <legend>Documentation files <span>{selectedText}</span></legend>
          <textarea
            className={`documentation-paths${errors.documentation ? ' error' : ''}`}
            value={documentationText}
            onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
              setDocumentationText(event.target.value);
              setErrors((current) => ({ ...current, documentation: undefined }));
            }}
            placeholder={'README.md\ndocs/setup.md'}
            rows={4}
            aria-label="Repository-relative documentation file paths, one per line"
          />
          <small className="field-help">Enter Markdown, reStructuredText, or plain-text paths relative to the project folder, one per line. DocProof checks only these files for its four supported categories; code and configuration files remain evidence sources.</small>
          {errors.documentation && <small className="field-error">{errors.documentation}</small>}
        </fieldset>

        <div className="setup-actions">
          <button type="button" className="button button-secondary" onClick={fillDemo}><Icon name="spark" size={15} /> Try Demo Project</button>
          <button type="submit" className="button button-primary">Run Verification <Icon name="play" size={15} /></button>
        </div>
      </form>
    </main>
  );
}
