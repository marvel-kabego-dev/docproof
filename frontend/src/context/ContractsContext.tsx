import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import {
  DEFAULT_BRANCH,
  DEFAULT_DOCUMENTATION,
  DEMO_DOCUMENTATION,
  DEMO_REPOSITORY,
} from '../constants';
import {
  approveFix,
  getContracts,
  getFixes,
  getVerifyStatus,
  rejectFix,
  reverifyContract,
  triggerVerification,
} from '../api/client';
import type {
  DocumentationContract,
  FixSuggestion,
  ProjectSelection,
  VerificationCoverage,
  VerificationRun,
  VerificationSummary,
} from '../types';
import {
  computeAreaScores,
  computeSummary,
  computeTrustScore,
  createCurrentHistoryRun,
  createFreshProjectSelection,
  deriveCoverage,
} from '../utils/verification';

type VerificationMode = 'idle' | 'running' | 'complete' | 'error';

interface ContractsContextValue {
  contracts: DocumentationContract[];
  fixes: FixSuggestion[];
  trustScoreAfter: number | null;
  verifyError: string;
  project: ProjectSelection;
  history: VerificationRun[];
  verificationMode: VerificationMode;
  lastVerifiedLabel: string;
  score: number;
  previousScore: number;
  summary: VerificationSummary;
  areaScores: ReturnType<typeof computeAreaScores>;
  coverage: VerificationCoverage;
  setProject: (project: ProjectSelection) => void;
  useDemoProject: () => void;
  startVerification: (selection?: ProjectSelection) => void;
  finishVerification: () => void;
  failVerification: () => void;
  approveContract: (contractId: string) => Promise<void>;
  rejectContract: (contractId: string) => Promise<void>;
  completeReverification: (contractId: string) => Promise<DocumentationContract>;
  getContract: (contractId?: string) => DocumentationContract | undefined;
  resetDemo: () => void;
  startNewRepository: () => void;
}

const ContractsContext = createContext<ContractsContextValue | undefined>(undefined);

const defaultProject: ProjectSelection = createFreshProjectSelection(DEFAULT_BRANCH, DEFAULT_DOCUMENTATION);

export function ContractsProvider({ children }: { children: ReactNode }) {
  const [contracts, setContracts] = useState<DocumentationContract[]>([]);
  const [fixes, setFixes] = useState<FixSuggestion[]>([]);
  const [trustScoreAfter, setTrustScoreAfter] = useState<number | null>(null);
  const [backendCoverage, setBackendCoverage] = useState<VerificationCoverage | null>(null);
  const [verifyError, setVerifyError] = useState('');
  const [project, setProject] = useState<ProjectSelection>(defaultProject);
  const [history, setHistory] = useState<VerificationRun[]>([]);
  const [verificationMode, setVerificationMode] = useState<VerificationMode>('idle');
  const [previousScore, setPreviousScore] = useState(0);
  const [lastVerifiedLabel, setLastVerifiedLabel] = useState('No checks run yet');

  // On mount: restore project from sessionStorage, then fetch live contracts
  // and verification status from the backend.
  useEffect(() => {
    // Restore project so the topbar still shows repo/branch after a refresh
    const saved = sessionStorage.getItem('docproof_project');
    if (saved) {
      try { setProject(JSON.parse(saved)); } catch { /* ignore */ }
    }

    getVerifyStatus()
      .then(({ status, error, coverage }) => {
        if (status === 'error') {
          setVerifyError(error || 'Verification failed.');
          setContracts([]);
          setFixes([]);
          setTrustScoreAfter(null);
          setBackendCoverage(null);
          setVerificationMode('error');
          return;
        }
        if (status === 'running') setVerificationMode('running');
        if (status === 'complete') {
          setVerificationMode('complete');
          setBackendCoverage(coverage ?? null);
        }
        return getContracts().then((data) => {
          if (data.length > 0) setContracts(data);
        });
      })
      .catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Persist project to sessionStorage whenever it changes
  useEffect(() => {
    if (project.repository) {
      sessionStorage.setItem('docproof_project', JSON.stringify(project));
    }
  }, [project]);

  const summary = useMemo(() => computeSummary(contracts), [contracts]);
  const score = useMemo(() => computeTrustScore(contracts), [contracts]);
  const areaScores = useMemo(() => computeAreaScores(contracts), [contracts]);
  const coverage = useMemo(
    () => backendCoverage ?? deriveCoverage(contracts, project.documentation),
    [backendCoverage, contracts, project.documentation],
  );

  const useDemoProject = useCallback(() => {
    setProject({
      repository: DEMO_REPOSITORY,
      branch: DEFAULT_BRANCH,
      documentation: [...DEMO_DOCUMENTATION],
    });
  }, []);

  // Fire POST /verify immediately when the user confirms a repository so the
  // backend pipeline starts running in parallel with the progress animation.
  const startVerification = useCallback((selection: ProjectSelection = project) => {
    setVerifyError('');
    setVerificationMode('running');
    setBackendCoverage(null);
    triggerVerification(selection).catch((error: unknown) => {
      setVerifyError(error instanceof Error ? error.message : 'Verification could not be started.');
      setContracts([]);
      setFixes([]);
      setTrustScoreAfter(null);
      setBackendCoverage(null);
      setVerificationMode('error');
    });
  }, [project]);

  // Called by VerificationRunning once the progress animation reaches 90%.
  // By this point POST /verify has already been sent; we just start polling
  // GET /verify/status until the backend reports complete or error.
  const finishVerification = useCallback(() => {
    const poll = window.setInterval(() => {
      getVerifyStatus()
        .then(({ status, error, trust_score_after, coverage }) => {
          if (status === 'complete') {
            window.clearInterval(poll);
            setTrustScoreAfter(trust_score_after);
            setBackendCoverage(coverage ?? null);
            return Promise.all([getContracts(), getFixes()]).then(([data, fixData]) => {
              setContracts(data);
              setFixes(fixData);
              setVerificationMode('complete');
              setLastVerifiedLabel('Just now');
              const run = createCurrentHistoryRun(data, project.branch || DEFAULT_BRANCH, 'api-verify', 'Just now');
              setHistory((current) => [run, ...current.map((item) => ({ ...item, current: false }))]);
            });
          }
          if (status === 'error') {
            window.clearInterval(poll);
            setVerifyError(error || 'Verification failed.');
            setContracts([]);
            setFixes([]);
            setTrustScoreAfter(null);
            setBackendCoverage(null);
            setVerificationMode('error');
          }
        })
        .catch(() => {
          window.clearInterval(poll);
          setVerifyError('Unable to retrieve verification status from the backend.');
          setContracts([]);
          setFixes([]);
          setTrustScoreAfter(null);
          setBackendCoverage(null);
          setVerificationMode('error');
        });
    }, 2000);
  }, [project]);

  const failVerification = useCallback(() => {
    setVerificationMode('error');
  }, []);

  const approveContract = useCallback(async (contractId: string) => {
    const updated = await approveFix(contractId);
    setContracts((current) =>
      current.map((contract) => (contract.id === contractId ? updated : contract)),
    );
  }, []);

  const rejectContract = useCallback(async (contractId: string) => {
    const updated = await rejectFix(contractId);
    setContracts((current) =>
      current.map((contract) => (contract.id === contractId ? updated : contract)),
    );
  }, []);

  const completeReverification = useCallback(async (contractId: string) => {
    const beforeScore = computeTrustScore(contracts);
    const updatedContract = await reverifyContract(contractId);
    if (updatedContract.coverage) {
      setBackendCoverage(updatedContract.coverage);
    }
    const previousIndex = contracts.findIndex((contract) => contract.id === contractId);
    const next = contracts.filter(
      (contract) => contract.id !== contractId && contract.id !== updatedContract.id,
    );
    next.splice(previousIndex < 0 ? next.length : Math.min(previousIndex, next.length), 0, updatedContract);

    setContracts(next);
    const run = createCurrentHistoryRun(next, project.branch || DEFAULT_BRANCH, 'api-fix', 'Just now');
    setHistory((current) => [run, ...current.map((item) => ({ ...item, current: false }))]);
    setPreviousScore(beforeScore);
    setLastVerifiedLabel('Just now');

    return updatedContract;
  }, [contracts, project.branch]);

  const getContract = useCallback(
    (contractId?: string) => contracts.find((contract) => contract.id === contractId),
    [contracts],
  );

  const startNewRepository = useCallback(() => {
    setContracts([]);
    setHistory([]);
    setVerificationMode('idle');
    setPreviousScore(0);
    setBackendCoverage(null);
    setLastVerifiedLabel('No checks run yet');
    setProject(createFreshProjectSelection(DEFAULT_BRANCH, DEFAULT_DOCUMENTATION));
    sessionStorage.removeItem('docproof_project');
  }, []);

  const resetDemo = useCallback(() => {
    // Re-fetch from backend so we get the current seed state
    getContracts()
      .then((data) => {
        setContracts(data);
        setPreviousScore(computeTrustScore(data));
      })
      .catch(() => {});
    setHistory([]);
    setVerificationMode('idle');
    setBackendCoverage(null);
    setLastVerifiedLabel('No checks run yet');
    setProject({
      repository: DEMO_REPOSITORY,
      branch: DEFAULT_BRANCH,
      documentation: [...DEMO_DOCUMENTATION],
    });
  }, []);

  const value = useMemo<ContractsContextValue>(() => ({
    contracts,
    fixes,
    trustScoreAfter,
    verifyError,
    project,
    history,
    verificationMode,
    lastVerifiedLabel,
    score,
    previousScore,
    summary,
    areaScores,
    coverage,
    setProject,
    useDemoProject,
    startVerification,
    finishVerification,
    failVerification,
    approveContract,
    rejectContract,
    completeReverification,
    getContract,
    resetDemo,
    startNewRepository,
  }), [
    contracts,
    fixes,
    trustScoreAfter,
    verifyError,
    project,
    history,
    verificationMode,
    lastVerifiedLabel,
    score,
    previousScore,
    summary,
    areaScores,
    coverage,
    useDemoProject,
    startVerification,
    finishVerification,
    failVerification,
    approveContract,
    rejectContract,
    completeReverification,
    getContract,
    resetDemo,
    startNewRepository,
  ]);

  return <ContractsContext.Provider value={value}>{children}</ContractsContext.Provider>;
}

export function useContracts() {
  const context = useContext(ContractsContext);
  if (!context) throw new Error('useContracts must be used within ContractsProvider');
  return context;
}
