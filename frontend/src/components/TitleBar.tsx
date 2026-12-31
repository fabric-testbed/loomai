'use client';
import React, { useState, useRef, useEffect } from 'react';
import { createPortal } from 'react-dom';
import '../styles/titlebar.css';
import '../styles/toolbar.css';
import { VERSION } from '../version';
import { checkForUpdate } from '../api/client';
import { assetUrl } from '../utils/assetUrl';
import type { UpdateInfo } from '../types/fabric';
import SparklesIcon from './SparklesIcon';
import ApprovalsTray from './ApprovalsTray';
import { codingAgentsLocalOnly } from '../utils/codingAgents';

interface AiToolInfo {
  id: string;
  name: string;
  icon: string;
}

type TopView = 'landing' | 'slices' | 'artifacts' | 'infrastructure' | 'jupyter' | 'ai' | 'chameleon' | 'sphere';

interface TitleBarProps {
  dark: boolean;
  currentView: TopView;
  onToggleDark: () => void;
  onViewChange: (view: TopView) => void;
  onOpenSettings: () => void;
  onOpenHelp: () => void;
  /** Starts the onboarding tour ("Take a tour" in the account menu). */
  onStartTour?: () => void;
  /** Opens Configure on the section that holds the conversation-sharing opt-in. */
  onOpenPrivacy?: () => void;
  /** Opens Configure on the section where Chameleon, SPHERE, and federated slices are enabled. */
  onOpenFacilitySettings?: () => void;
  onGoHome: () => void;
  /** Opens (or hides) the LoomAI assistant panel. */
  onAskLoomAI?: () => void;
  /** Whether the assistant panel is showing; drives aria-pressed on Ask LoomAI. */
  assistantOpen?: boolean;
  aiTools?: AiToolInfo[];
  selectedAiTool?: string | null;
  chameleonEnabled?: boolean;
  sphereEnabled?: boolean;
  federatedEnabled?: boolean;
  onLaunchAiTool?: (toolId: string) => void;
  /** Opens a coding agent's terminal in the side console panel, beside the slice views. */
  onOpenAiToolBeside?: (toolId: string, label: string) => void;
  hasToken?: boolean;
  tokenExpired?: boolean;
  userEmail?: string;
  userName?: string;
  onLogout?: () => void;
}

// PEARC '26 paper — shown in the "Cite LoomAI" dialog.
const CITATION_DOI_URL = 'https://doi.org/10.1145/3785462.3815878';
const CITATION_TEXT =
  "Paul Ruth and Komal Thareja. 2026. LoomAI: An AI-Augmented Interface for Designing, Deploying, and Automating Experiments on FABRIC. In Proceedings of the Practice and Experience in Advanced Research Computing 2026: Resilient Roots + Empowered Communities (PEARC '26). Association for Computing Machinery, New York, NY, USA, Article 59. https://doi.org/10.1145/3785462.3815878";
const CITATION_BIBTEX = `@inproceedings{10.1145/3785462.3815878,
author = {Ruth, Paul and Thareja, Komal},
title = {LoomAI: An AI-Augmented Interface for Designing, Deploying, and Automating Experiments on FABRIC},
year = {2026},
isbn = {9798400723773},
publisher = {Association for Computing Machinery},
address = {New York, NY, USA},
url = {https://doi.org/10.1145/3785462.3815878},
doi = {10.1145/3785462.3815878},
abstract = {In distributed systems and networking research, translating theoretical ideas into real experiments remains difficult. Researchers spend much of their time on implementation details, including infrastructure provisioning, software configuration, and data collection, rather than the scientific questions that motivate the work. AI can help automate experiment execution so researchers can focus on research questions and interpretation. We present LoomAI, an open-source, browser-based graphical interface for the international FABRIC testbed that takes a step toward this vision. LoomAI enables AI-assisted design, deployment, and autonomous execution of experiments on FABRIC and other testbeds. It introduces Weaves, packaged experiments that provision slices, autonomously manage execution, collect and analyze data, and present results in an embedded JupyterLab. LoomAI integrates with the FABRIC Artifact Manager for community sharing and supports both commercial AI tools such as Claude Code and open-weight models hosted on FABRIC and National Research Platform (NRP) GPUs at no cost, keeping researcher data off commercial infrastructure. LoomAI is FABRIC’s effort toward AI-augmented research experimentation.},
booktitle = {Proceedings of the Practice and Experience in Advanced Research Computing 2026: Resilient Roots + Empowered Communities},
articleno = {59},
numpages = {5},
keywords = {FABRIC testbed, network experimentation, graphical user interface, AI-assisted research, topology visualization, experiment management},
series = {PEARC '26}
}`;

/** A top-level tab that switches the main view. JupyterLab is a link, not a view. */
const TABS: Array<{ key: TopView; label: string; desc: string }> = [
  { key: 'landing', label: 'Home', desc: 'Home — quick-start cards, setup, and guided tours' },
  { key: 'infrastructure', label: 'FABRIC', desc: 'FABRIC — testbed slices, resources, and availability' },
  { key: 'artifacts', label: 'Marketplace', desc: 'Marketplace — browse, publish, and download experiment artifacts' },
];

type FacilityFlag = 'chameleonEnabled' | 'sphereEnabled' | 'federatedEnabled';

/**
 * Entries under the Facilities tab. Adding a facility is one entry here plus
 * its enable flag: the tab, the menu, and the active-state label follow.
 * `group: 'facility'` entries list first; `group: 'federated'` entries list
 * after a divider (they span facilities rather than being one).
 */
const FACILITIES: Array<{
  key: TopView;
  label: string;
  /** Shown on the tab itself while this view is active ("Chameleon ▾"). */
  tabLabel: string;
  hint: string;
  icon: string;
  group: 'facility' | 'federated';
  flag: FacilityFlag;
}> = [
  { key: 'chameleon', label: 'Chameleon Cloud', tabLabel: 'Chameleon', hint: 'leases, bare metal', icon: '__chameleon_logo__', group: 'facility', flag: 'chameleonEnabled' },
  { key: 'sphere', label: 'SPHERE', tabLabel: 'SPHERE', hint: 'realizations', icon: '__sphere_logo__', group: 'facility', flag: 'sphereEnabled' },
  { key: 'slices', label: 'Federated slices', tabLabel: 'Federated', hint: 'across facilities', icon: '__federated_icon__', group: 'federated', flag: 'federatedEnabled' },
];

/** Move focus between a menu's items with the arrow keys, Home and End. */
function handleMenuArrowKeys(e: React.KeyboardEvent<HTMLElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
  const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]'));
  if (!items.length) return;
  e.preventDefault();
  const i = items.indexOf(document.activeElement as HTMLElement);
  let next = 0;
  if (e.key === 'ArrowDown') next = i < 0 ? 0 : (i + 1) % items.length;
  else if (e.key === 'ArrowUp') next = i <= 0 ? items.length - 1 : i - 1;
  else if (e.key === 'End') next = items.length - 1;
  items[next].focus();
}

function ViewIcon({ icon, size = 12, dark }: { icon: string; size?: number; dark?: boolean }) {
  if (icon === '__fabric_logo__') {
    const src = dark ? assetUrl('/fabric_wave_light.png') : assetUrl('/fabric_wave_dark.png');
    return <img src={src} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  if (icon === '__jupyter_logo__') {
    return <img src={assetUrl('/jupyter-icon.svg')} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  if (icon === '__chameleon_logo__') {
    return <img src={assetUrl('/chameleon-icon.png')} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  if (icon === '__sphere_logo__') {
    // Inline globe/sphere mark for SPHERE (sphere-project.net).
    const c = dark ? '#7ec8ff' : '#1f6a8c';
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" fill="none" style={{ verticalAlign: 'middle' }} aria-hidden>
        <circle cx="12" cy="12" r="9.5" stroke={c} strokeWidth="1.6" />
        <ellipse cx="12" cy="12" rx="4.2" ry="9.5" stroke={c} strokeWidth="1.4" />
        <line x1="2.5" y1="12" x2="21.5" y2="12" stroke={c} strokeWidth="1.4" />
        <path d="M4 7.5 Q12 10.5 20 7.5" stroke={c} strokeWidth="1.2" fill="none" />
        <path d="M4 16.5 Q12 13.5 20 16.5" stroke={c} strokeWidth="1.2" fill="none" />
      </svg>
    );
  }
  if (icon === '__loomai_icon__') {
    return <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  if (icon === '__federated_icon__' || icon === '__composite_icon__') {
    return <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  if (icon === '__marketplace_icon__') {
    return <img src={assetUrl('/marketplace-icon-transparent.svg')} alt="" style={{ height: size, verticalAlign: 'middle' }} />;
  }
  return <>{icon}</>;
}

export default React.memo(function TitleBar({ dark, currentView, onToggleDark, onViewChange, onOpenSettings, onOpenHelp, onStartTour, onOpenPrivacy, onOpenFacilitySettings, onGoHome, onAskLoomAI, assistantOpen, aiTools, selectedAiTool, onLaunchAiTool, onOpenAiToolBeside, chameleonEnabled, sphereEnabled, federatedEnabled, hasToken, tokenExpired, userEmail, userName, onLogout }: TitleBarProps) {
  const isHubMode = typeof window !== 'undefined' && !!(window as any).__LOOMAI_BASE_PATH;
  const [facilitiesOpen, setFacilitiesOpen] = useState(false);
  const [aiMenuOpen, setAiMenuOpen] = useState(false);
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
  const [updateOpen, setUpdateOpen] = useState(false);
  const [copiedPull, setCopiedPull] = useState(false);
  const [copiedRun, setCopiedRun] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [logoutConfirm, setLogoutConfirm] = useState(false);
  const [citeOpen, setCiteOpen] = useState(false);
  const [copiedCite, setCopiedCite] = useState(false);
  const facilitiesRef = useRef<HTMLDivElement>(null);
  const aiMenuRef = useRef<HTMLDivElement>(null);
  const updateRef = useRef<HTMLDivElement>(null);
  const userMenuRef = useRef<HTMLDivElement>(null);
  const citeModalRef = useRef<HTMLDivElement>(null);

  const facilityFlags: Record<FacilityFlag, boolean> = {
    chameleonEnabled: !!chameleonEnabled,
    sphereEnabled: !!sphereEnabled,
    federatedEnabled: !!federatedEnabled,
  };
  const enabledFacilities = FACILITIES.filter((f) => facilityFlags[f.flag]);
  const facilityEntries = enabledFacilities.filter((f) => f.group === 'facility');
  const federatedEntries = enabledFacilities.filter((f) => f.group === 'federated');
  const activeFacility = FACILITIES.find((f) => f.key === currentView);

  // On the hosted hub without the credential boundary only the LoomAI
  // assistant runs; the coding agents are folded into one "run LoomAI locally"
  // note (PR #145). Behind the boundary they are offered as locally.
  const agentsLocalOnly = codingAgentsLocalOnly();
  const menuAiTools = (aiTools || []).filter((tool) => !agentsLocalOnly || tool.id === 'loomai');
  const localOnlyTools = agentsLocalOnly ? (aiTools || []).filter((tool) => tool.id !== 'loomai') : [];

  // Check for updates on mount
  useEffect(() => {
    checkForUpdate().then(setUpdateInfo).catch(() => {});
  }, []);

  // Close dropdowns on outside click
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (facilitiesRef.current && !facilitiesRef.current.contains(e.target as Node)) setFacilitiesOpen(false);
      if (aiMenuRef.current && !aiMenuRef.current.contains(e.target as Node)) setAiMenuOpen(false);
      if (updateRef.current && !updateRef.current.contains(e.target as Node)) setUpdateOpen(false);
      if (userMenuRef.current && !userMenuRef.current.contains(e.target as Node)) {
        setUserMenuOpen(false);
        setLogoutConfirm(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  // Escape closes whichever title-bar menu is open and returns focus to the
  // control that opened it (the Cite dialog has its own Escape handling).
  const anyMenuOpen = facilitiesOpen || aiMenuOpen || userMenuOpen || updateOpen;
  useEffect(() => {
    if (!anyMenuOpen) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      const owner = [facilitiesRef, aiMenuRef, userMenuRef, updateRef]
        .map((r) => r.current)
        .find((el) => el && el.contains(document.activeElement));
      setFacilitiesOpen(false);
      setAiMenuOpen(false);
      setUserMenuOpen(false);
      setLogoutConfirm(false);
      setUpdateOpen(false);
      (owner?.querySelector<HTMLElement>('[aria-haspopup]') ?? owner?.querySelector<HTMLElement>('button'))?.focus();
    };
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [anyMenuOpen]);

  // Opening a menu from the keyboard moves focus to its first item.
  useEffect(() => {
    if (facilitiesOpen) facilitiesRef.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [facilitiesOpen]);
  useEffect(() => {
    if (aiMenuOpen) aiMenuRef.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [aiMenuOpen]);

  const tokenText = hasToken && !tokenExpired ? 'Active' : tokenExpired ? 'Expired' : 'No Token';
  const tokenClass = hasToken && !tokenExpired ? 'title-token-active' : tokenExpired ? 'title-token-expired' : 'title-token-none';
  const tokenStatus = <span className={`title-token-status ${tokenClass}`}>{tokenText}</span>;

  const renderFacilityItem = (f: (typeof FACILITIES)[number]) => {
    const active = currentView === f.key;
    return (
      <button
        key={f.key}
        type="button"
        role="menuitem"
        className={`title-pill-option title-facility-item${active ? ' active' : ''}`}
        aria-current={active ? 'page' : undefined}
        onClick={() => { setFacilitiesOpen(false); onViewChange(f.key); }}
        data-testid={`titlebar-facility-${f.key}`}
      >
        <span className="title-pill-option-icon"><ViewIcon icon={f.icon} size={14} dark={dark} /></span>
        <span className="title-facility-label">{f.label}</span>
        <span className="title-facility-hint">{f.hint}</span>
      </button>
    );
  };

  const handleVersionClick = () => {
    setUpdateOpen(!updateOpen);
  };

  const handleCopyPull = () => {
    navigator.clipboard.writeText('docker compose pull\ndocker compose up -d').then(() => {
      setCopiedPull(true);
      setTimeout(() => setCopiedPull(false), 2000);
    });
  };

  const handleCopyRun = () => {
    navigator.clipboard.writeText('docker pull fabrictestbed/loomai:latest\ndocker run -d -p 3000:3000 \\\n  -v fabric_work:/home/fabric/work \\\n  fabrictestbed/loomai:latest').then(() => {
      setCopiedRun(true);
      setTimeout(() => setCopiedRun(false), 2000);
    });
  };

  const formatDate = (dateStr: string | null) => {
    if (!dateStr) return '';
    try {
      return new Date(dateStr).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
    } catch {
      return dateStr;
    }
  };

  // Add "(beta)" suffix for versions starting with 0
  const displayVersion = (v: string) => {
    const clean = v.replace(/^v/, '');
    return clean.startsWith('0.') ? `${clean} (beta)` : clean;
  };


  return (
    <div className="title-bar">
      <div className="title-left">
        <span className="loomai-header-brand" onClick={onGoHome} style={{ cursor: 'pointer' }} title="Go to LoomAI home">
          <img src={assetUrl('/loomai-icon-transparent.svg')} alt="" className="loomai-header-icon" />
          <img src={assetUrl('/loomai-wordmark-transparent-dark-ink-trimmed.svg')} alt="LoomAI" className="loomai-header-wordmark" />
        </span>
        <div className="title-version-wrapper" ref={updateRef}>
          <button className="title-version-btn" onClick={handleVersionClick} title="Version info and updates">
            <span className="title-version">v{displayVersion(VERSION)}</span>
            {updateInfo?.update_available && <span className="title-update-badge" />}
          </button>
          {updateOpen && (
            <div className="title-update-panel">
              {updateInfo?.update_available ? (
                <>
                  <div className="title-update-header">Update Available</div>
                  <div className="title-update-versions">
                    <span className="title-update-current">v{displayVersion(updateInfo.current_version)}</span>
                    <span className="title-update-arrow">{'\u2192'}</span>
                    <span className="title-update-latest">v{displayVersion(updateInfo.latest_version)}</span>
                  </div>
                  {updateInfo.published_at && (
                    <div className="title-update-date">Published {formatDate(updateInfo.published_at)}</div>
                  )}
                </>
              ) : (
                <>
                  <div className="title-update-header title-update-header-current">
                    LoomAI v{displayVersion(VERSION)}
                  </div>
                  <div className="title-update-status-ok">{'\u2713'} You are running the latest version</div>
                </>
              )}
              {!window.__LOOMAI_BASE_PATH && (
                <>
                  <div className="title-update-divider" />
                  <div className="title-update-section-label">Update to latest:</div>
                  <div className="title-update-command">
                    <pre>docker compose pull{'\n'}docker compose up -d</pre>
                    <button className="title-update-copy" onClick={handleCopyPull}>
                      {copiedPull ? 'Copied!' : 'Copy'}
                    </button>
                  </div>
                  <div className="title-update-divider" />
                  <div className="title-update-section-label">Fresh install:</div>
                  <div className="title-update-command">
                    <pre>docker pull fabrictestbed/loomai:latest{'\n'}docker run -d -p 3000:3000 \{'\n'}  -v fabric_work:/home/fabric/work \{'\n'}  fabrictestbed/loomai:latest</pre>
                    <button className="title-update-copy" onClick={handleCopyRun}>
                      {copiedRun ? 'Copied!' : 'Copy'}
                    </button>
                  </div>
                </>
              )}
              <div className="title-update-divider" />
              <div className="title-update-links">
                <a
                  className="title-update-link"
                  href={updateInfo?.docker_hub_url || `https://hub.docker.com/r/fabrictestbed/loomai`}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  View on Docker Hub {'\u2197'}
                </a>
                <a
                  className="title-update-link"
                  href="https://github.com/fabric-testbed/loomai"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  View on GitHub {'\u2197'}
                </a>
              </div>
            </div>
          )}
        </div>
      </div>
      <nav className="title-tabs" aria-label="Views" data-help-id="titlebar.tabs">
        {TABS.slice(0, 2).map((t) => (
          <button
            key={t.key}
            type="button"
            className={`title-tab${currentView === t.key ? ' active' : ''}`}
            aria-current={currentView === t.key ? 'page' : undefined}
            onClick={() => onViewChange(t.key)}
            title={t.desc}
            data-testid={`titlebar-tab-${t.key}`}
          >
            {t.label}
          </button>
        ))}

        {enabledFacilities.length > 0 && (
          <div className="title-tab-menu-wrapper" ref={facilitiesRef} data-help-id="titlebar.facilities">
            <button
              type="button"
              className={`title-tab title-tab-facilities${activeFacility ? ' active' : ''}${facilitiesOpen ? ' open' : ''}`}
              aria-haspopup="menu"
              aria-expanded={facilitiesOpen}
              aria-controls="titlebar-facilities-menu"
              aria-current={activeFacility ? 'page' : undefined}
              onClick={() => { setFacilitiesOpen(!facilitiesOpen); setAiMenuOpen(false); }}
              onKeyDown={(e) => { if (e.key === 'ArrowDown' && !facilitiesOpen) { e.preventDefault(); setFacilitiesOpen(true); } }}
              title="Other facilities and federated slices"
              data-testid="titlebar-tab-facilities"
            >
              {activeFacility ? activeFacility.tabLabel : 'Facilities'}
              <span className="title-tab-caret" aria-hidden="true">{facilitiesOpen ? '▴' : '▾'}</span>
            </button>
            {facilitiesOpen && (
              <div
                id="titlebar-facilities-menu"
                className="title-pill-dropdown title-tab-menu"
                role="menu"
                aria-label="Facilities"
                onKeyDown={handleMenuArrowKeys}
              >
                {facilityEntries.length > 0 && (
                  <div className="title-menu-heading" aria-hidden="true">Enabled facilities</div>
                )}
                {facilityEntries.map((f) => renderFacilityItem(f))}
                {facilityEntries.length > 0 && federatedEntries.length > 0 && (
                  <div className="title-menu-divider" role="separator" />
                )}
                {federatedEntries.map((f) => renderFacilityItem(f))}
                <div className="title-menu-divider" role="separator" />
                <button
                  type="button"
                  role="menuitem"
                  className="title-pill-option title-menu-link"
                  onClick={() => { setFacilitiesOpen(false); (onOpenFacilitySettings || onOpenSettings)(); }}
                  data-testid="titlebar-add-facility"
                >
                  Add a facility in Settings
                </button>
              </div>
            )}
          </div>
        )}

        {TABS.slice(2).map((t) => (
          <button
            key={t.key}
            type="button"
            className={`title-tab${currentView === t.key ? ' active' : ''}`}
            aria-current={currentView === t.key ? 'page' : undefined}
            onClick={() => onViewChange(t.key)}
            title={t.desc}
            data-testid={`titlebar-tab-${t.key}`}
          >
            {t.label}
          </button>
        ))}
        <a
          className="title-tab"
          href={`${(typeof window !== 'undefined' && (window as any).__LOOMAI_BASE_PATH) || ''}/jupyter/lab`}
          target="_blank"
          rel="noopener noreferrer"
          title="JupyterLab — interactive notebooks (opens in a new tab)"
          data-testid="titlebar-tab-jupyter"
        >
          JupyterLab <span aria-hidden="true">{'↗'}</span>
          <span className="title-sr-only"> (opens in a new tab)</span>
        </a>
      </nav>

      <div className="title-right">
        {/* Ask LoomAI: the most prominent control. The caret beside it lists
            the AI tools (full-screen LoomAI and the coding agents) that used
            to live in the View menu. */}
        <div className="title-ask-wrapper" ref={aiMenuRef} data-help-id="titlebar.ask">
          <button
            type="button"
            className={`title-ask-btn${menuAiTools.length > 0 || localOnlyTools.length > 0 ? ' has-caret' : ''}`}
            onClick={() => { setAiMenuOpen(false); onAskLoomAI?.(); }}
            aria-pressed={assistantOpen === undefined ? undefined : assistantOpen}
            title={assistantOpen ? 'Hide the LoomAI assistant' : 'Ask the LoomAI assistant'}
            data-testid="titlebar-ask-loomai"
          >
            <SparklesIcon size={18} />
            <span className="title-ask-label">Ask LoomAI</span>
          </button>
          {(menuAiTools.length > 0 || localOnlyTools.length > 0) && (
            <button
              type="button"
              className={`title-ask-caret${aiMenuOpen ? ' open' : ''}`}
              aria-haspopup="menu"
              aria-expanded={aiMenuOpen}
              aria-controls="titlebar-ai-tools-menu"
              aria-label="AI tools"
              title="AI tools"
              onClick={() => { setAiMenuOpen(!aiMenuOpen); setFacilitiesOpen(false); }}
              onKeyDown={(e) => { if (e.key === 'ArrowDown' && !aiMenuOpen) { e.preventDefault(); setAiMenuOpen(true); } }}
              data-testid="titlebar-ai-tools-toggle"
            >
              <span aria-hidden="true">{aiMenuOpen ? '▴' : '▾'}</span>
            </button>
          )}
          {aiMenuOpen && (
            <div
              id="titlebar-ai-tools-menu"
              className="title-pill-dropdown title-ai-menu"
              role="menu"
              aria-label="AI tools"
              onKeyDown={handleMenuArrowKeys}
            >
              <div className="title-menu-heading" aria-hidden="true">AI tools</div>
              {menuAiTools.map((tool) => {
                const active = currentView === 'ai' && selectedAiTool === tool.id;
                const besideAvailable = tool.id !== 'loomai' && !!onOpenAiToolBeside;
                const item = (
                  <button
                    key={tool.id}
                    type="button"
                    role="menuitem"
                    className={`title-pill-option ${active ? 'active' : ''}`}
                    aria-current={active ? 'page' : undefined}
                    onClick={() => { onLaunchAiTool?.(tool.id); setAiMenuOpen(false); }}
                  >
                    <span className="title-pill-option-icon">
                      {tool.id === 'loomai' ? <SparklesIcon size={14} /> : tool.icon.startsWith('__') ? <ViewIcon icon={tool.icon} size={12} dark={dark} /> : tool.icon}
                    </span>
                    {tool.id === 'loomai' ? 'LoomAI (full screen)' : tool.name}
                    <span className={`title-pill-ai-tag ${tool.id === 'claude' ? 'paid' : 'free'}`}>
                      {tool.id === 'claude' ? 'Paid' : 'Free'}
                    </span>
                  </button>
                );
                if (!besideAvailable) return item;
                return (
                  <div key={tool.id} className="title-ai-menu-row">
                    {item}
                    <button
                      type="button"
                      role="menuitem"
                      className="title-pill-option title-ai-beside"
                      data-testid={`titlebar-ai-beside-${tool.id}`}
                      title={`Open ${tool.name} beside your slices`}
                      aria-label={`Open ${tool.name} beside your slices`}
                      onClick={() => { onOpenAiToolBeside?.(tool.id, tool.name); setAiMenuOpen(false); }}
                    >
                      {'◫'}
                    </button>
                  </div>
                );
              })}
              {localOnlyTools.length > 0 && (
                <a
                  role="menuitem"
                  className="title-pill-option title-pill-option-note"
                  href="https://github.com/fabric-testbed/loomai"
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="titlebar-local-tools-note"
                  title={`Available when you run LoomAI locally with Docker: ${localOnlyTools.map((t) => t.name).join(', ')}`}
                  onClick={() => setAiMenuOpen(false)}
                >
                  <span className="title-pill-option-icon">{'…'}</span>
                  {localOnlyTools.length} coding agents: run LoomAI locally {'↗'}
                </a>
              )}
            </div>
          )}
        </div>

        {/* Agent calls waiting for the user's approval, from any surface; hidden when none */}
        <ApprovalsTray />

        {/* User pill -- opens a dropdown with Settings / Help / Theme / Sign out.
            The token status stays visible on the pill; name and email move
            into the menu header. */}
        <div className="title-user-menu-wrapper" ref={userMenuRef}>
          <button
            className={
              'title-user-pill title-user-pill-btn'
              + (tokenExpired ? ' title-token-expired-pill' : '')
              + (!hasToken && !tokenExpired ? ' title-token-none-pill' : '')
            }
            onClick={() => { setUserMenuOpen(!userMenuOpen); setLogoutConfirm(false); }}
            title={userName || userEmail || 'Account menu'}
            aria-haspopup="menu"
            aria-expanded={userMenuOpen}
            data-help-id="titlebar.user"
          >
            {tokenStatus}
            {(userName || userEmail) && hasToken && !tokenExpired && (
              <span className="title-user-avatar" aria-hidden="true">{(userName || userEmail || '').charAt(0).toUpperCase()}</span>
            )}
            <span className="title-pill-arrow" aria-hidden="true">{userMenuOpen ? '▴' : '▾'}</span>
          </button>
          {userMenuOpen && (
            <div className="title-user-menu">
              {(userName || userEmail) && (
                <div className="title-user-menu-header" data-testid="titlebar-account-header">
                  {userName && <div className="title-user-menu-name">{userName}</div>}
                  <div className="title-user-menu-meta">
                    {userEmail && <span className="title-user-menu-email">{userEmail}</span>}
                    {userEmail && ' · '}
                    <span className={`title-user-menu-token ${tokenClass}`}>{tokenText}</span>
                  </div>
                </div>
              )}
              <button
                className="title-user-menu-item"
                onClick={() => { setUserMenuOpen(false); onOpenSettings(); }}
                data-help-id="titlebar.settings"
              >
                <span className="title-user-menu-icon">{'\u2699'}</span> Settings
              </button>
              <button
                className="title-user-menu-item"
                onClick={() => { setUserMenuOpen(false); onOpenHelp(); }}
                data-help-id="titlebar.help"
              >
                <span className="title-user-menu-icon">?</span> Help
              </button>
              {onStartTour && (
                <button
                  className="title-user-menu-item"
                  onClick={() => { setUserMenuOpen(false); onStartTour(); }}
                  data-help-id="titlebar.tour"
                  data-testid="titlebar-take-tour"
                >
                  <span className="title-user-menu-icon">{'\u2728'}</span> Take a tour
                </button>
              )}
              <a
                className="title-user-menu-item"
                href="https://learn.fabric-testbed.net/forums/"
                target="_blank"
                rel="noopener noreferrer"
                onClick={() => setUserMenuOpen(false)}
                data-help-id="titlebar.feedback"
                data-testid="titlebar-feedback"
              >
                <span className="title-user-menu-icon">{'\u2709'}</span> Feedback &amp; support {'\u2197'}
              </a>
              {onOpenPrivacy && (
                <button
                  className="title-user-menu-item"
                  onClick={() => { setUserMenuOpen(false); onOpenPrivacy(); }}
                  data-help-id="titlebar.privacy"
                  data-testid="titlebar-privacy"
                >
                  <span className="title-user-menu-icon">{'\u26E8'}</span> Privacy &amp; data
                </button>
              )}
              <button
                className="title-user-menu-item"
                onClick={() => { setUserMenuOpen(false); setCopiedCite(false); setCiteOpen(true); }}
                data-help-id="titlebar.cite"
              >
                <span className="title-user-menu-icon">{'❝'}</span> Cite LoomAI
              </button>
              <button
                className="title-user-menu-item"
                onClick={onToggleDark}
                data-help-id="titlebar.theme"
              >
                <span className="title-user-menu-icon">{dark ? '\u2600' : '\u263E'}</span>
                {dark ? 'Light mode' : 'Dark mode'}
              </button>
              {onLogout && (
                <>
                  <div className="title-user-menu-divider" />
                  {logoutConfirm ? (
                    <div className="title-user-menu-confirm">
                      <span className="title-user-menu-confirm-text">
                        {isHubMode ? 'Stop server and sign out?' : 'Sign out?'}
                      </span>
                      <div className="title-user-menu-confirm-actions">
                        <button
                          className="title-user-menu-confirm-no"
                          onClick={() => setLogoutConfirm(false)}
                        >Cancel</button>
                        <button
                          className="title-user-menu-confirm-yes"
                          onClick={() => { setUserMenuOpen(false); setLogoutConfirm(false); onLogout(); }}
                        >Sign out</button>
                      </div>
                    </div>
                  ) : (
                    <button
                      className="title-user-menu-item title-user-menu-item-danger"
                      onClick={() => setLogoutConfirm(true)}
                    >
                      <span className="title-user-menu-icon">{'\u23FB'}</span>
                      {isHubMode ? 'Stop server & sign out' : 'Sign out'}
                    </button>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </div>

      {citeOpen && createPortal(
        <div
          className="toolbar-modal-overlay"
          style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', background: 'rgba(0,0,0,0.5)', zIndex: 99999 }}
          onClick={() => setCiteOpen(false)}
          data-testid="cite-loomai-modal"
        >
          <div
            ref={citeModalRef}
            className="toolbar-modal"
            style={{ maxWidth: 640, maxHeight: '80vh', overflowY: 'auto' }}
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-modal="true"
            aria-labelledby="cite-loomai-title"
          >
            <h4 id="cite-loomai-title">Cite LoomAI</h4>
            <p>
              If LoomAI helped your research, please cite our PEARC &rsquo;26 paper
              {' '}(<a href={CITATION_DOI_URL} target="_blank" rel="noreferrer">doi:10.1145/3785462.3815878</a>):
            </p>
            <p style={{ color: 'var(--fabric-text)', userSelect: 'text' }}>{CITATION_TEXT}</p>
            <pre
              style={{
                background: 'var(--fabric-light, #f8f9fa)',
                border: '1px solid var(--fabric-border-solid, rgba(87, 152, 188, 0.35))',
                borderRadius: 4,
                padding: '10px 12px',
                fontSize: 11,
                lineHeight: 1.45,
                maxHeight: '32vh',
                overflow: 'auto',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
                userSelect: 'text',
                margin: 0,
              }}
            >{CITATION_BIBTEX}</pre>
            <div className="toolbar-modal-actions">
              <button onClick={() => setCiteOpen(false)}>Close</button>
              <button
                onClick={() => {
                  navigator.clipboard.writeText(CITATION_TEXT).catch(() => {});
                }}
              >Copy Citation</button>
              <button
                className="primary"
                onClick={() => {
                  navigator.clipboard.writeText(CITATION_BIBTEX).then(() => {
                    setCopiedCite(true);
                    setTimeout(() => setCopiedCite(false), 2000);
                  }).catch(() => {});
                }}
              >{copiedCite ? 'Copied!' : 'Copy BibTeX'}</button>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  );
});
