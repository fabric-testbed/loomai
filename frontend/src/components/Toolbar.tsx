'use client';
import React, { useState, useRef, useEffect } from 'react';
import type { SliceSummary } from '../types/fabric';
import Tooltip from './Tooltip';
import '../styles/toolbar.css';
import { Modal } from './Modal';

const TERMINAL_STATES = new Set(['Dead', 'Closing', 'StableError']);

interface ToolbarProps {
  slices: SliceSummary[];
  selectedSlice: string;   // slice ID (UUID or draft-UUID)
  sliceState: string;
  dirty: boolean;
  sliceValid: boolean;
  loading: boolean;
  onSelectSlice: (id: string) => void;
  onCreateSlice: (name: string) => void;
  onSubmit: () => void;
  onRefreshSlices: () => void;
  onDeleteSlice: () => void;
  onRefreshTopology: () => void;
  infraLoading: boolean;
  onCloneSlice?: (newName: string) => void;
  listLoaded: boolean;
  onLoadSlices: () => void;
  infraLoaded: boolean;
  statusMessage?: string;
  onSaveSliceTemplate?: () => void;
  onSaveExperiment?: () => void;
  canSaveExperiment?: boolean;
  onArchiveSlice?: () => void;
  onArchiveAllTerminal?: () => void;
  hasErrors?: boolean;
  onRunBootConfig?: () => void;
  bootConfigRunning?: boolean;
}

export default React.memo(function Toolbar(props: ToolbarProps) {
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const [creating, setCreating] = useState(false);
  const [newSliceName, setNewSliceName] = useState('');
  const [cloning, setCloning] = useState(false);
  const [cloneName, setCloneName] = useState('');

  // Combo box state for slice selector
  const [sliceFilter, setSliceFilter] = useState('');
  const [sliceDropOpen, setSliceDropOpen] = useState(false);
  const comboRef = useRef<HTMLDivElement>(null);

  // Close dropdown on outside click
  useEffect(() => {
    if (!sliceDropOpen) return;
    const handler = (e: MouseEvent) => {
      if (comboRef.current && !comboRef.current.contains(e.target as Node)) {
        setSliceDropOpen(false);
        setSliceFilter('');
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [sliceDropOpen]);

  const handleDeleteConfirm = () => {
    props.onDeleteSlice();
    setConfirmingDelete(false);
  };


  const handleCreate = () => {
    if (newSliceName.trim()) {
      props.onCreateSlice(newSliceName.trim());
      setNewSliceName('');
      setCreating(false);
    }
  };

  const handleClone = () => {
    if (cloneName.trim()) {
      props.onCloneSlice?.(cloneName.trim());
      setCloneName('');
      setCloning(false);
    }
  };

  // Derive display name from selected ID
  const selectedSummary = props.slices.find(s => s.id === props.selectedSlice);
  const selectedName = selectedSummary?.name || '';
  // Another project member's slice: viewable, never modified from here.
  const readOnly = !!selectedSummary?.read_only;
  const readOnlyTip = `Owned by ${selectedSummary?.owner_email || 'another project member'} \u2014 read-only in LoomAI`;

  const isDraft = props.sliceState === 'Draft';
  const canSubmit = isDraft || props.dirty;
  const hasSlice = !!props.selectedSlice && !!props.sliceState;
  const isTerminal = TERMINAL_STATES.has(props.sliceState);
  const hasTerminalSlices = props.slices.some(s => !s.read_only && TERMINAL_STATES.has(s.state));


  return (
    <div className="toolbar" data-testid="slice-toolbar">
      {/* --- Slice Group (selector + actions) --- */}
      <div className="toolbar-group">
        <span className="toolbar-group-label">Slice</span>

        {/* Refresh all slices (list + current) */}
        <Tooltip text={props.listLoaded ? 'Refresh all slices from FABRIC (list and current slice)' : 'Fetch your slices from FABRIC'}>
          <button
            className="toolbar-btn toolbar-btn-list"
            onClick={props.listLoaded ? props.onRefreshSlices : props.onLoadSlices}
            disabled={props.loading}
            data-testid="toolbar-refresh-slices"
          >
            {props.listLoaded ? '\u21BB Refresh Slices' : 'Load Slices'}
          </button>
        </Tooltip>

        <div className="slice-combo" ref={comboRef} data-help-id="toolbar.slice-selector" data-testid="slice-selector">
          <input
            type="text"
            className="slice-combo-input"
            placeholder={selectedName || '-- Select Slice --'}
            value={sliceDropOpen ? sliceFilter : (selectedName || '')}
            aria-label="Select slice"
            data-testid="slice-selector-input"
            onChange={(e) => { setSliceFilter(e.target.value); if (!sliceDropOpen) setSliceDropOpen(true); }}
            onFocus={() => { setSliceDropOpen(true); setSliceFilter(''); }}
            onKeyDown={(e) => {
              if (e.key === 'Escape') { setSliceDropOpen(false); setSliceFilter(''); (e.target as HTMLElement).blur(); }
            }}
          />
          <button
            className="slice-combo-toggle"
            onClick={() => { setSliceDropOpen(!sliceDropOpen); setSliceFilter(''); }}
            tabIndex={-1}
            aria-label="Toggle slice selector"
            data-testid="slice-selector-toggle"
          >
            {sliceDropOpen ? '\u25B4' : '\u25BE'}
          </button>
          {sliceDropOpen && (() => {
            const q = sliceFilter.toLowerCase();
            const matches = (s: SliceSummary) =>
              s.name.toLowerCase().includes(q) || (!!s.owner_email && s.owner_email.toLowerCase().includes(q));
            const own = props.slices.filter((s) => !s.read_only);
            const activeSlices = own.filter((s) => s.state !== 'Draft' && !TERMINAL_STATES.has(s.state) && matches(s));
            const terminalSlices = own.filter((s) => TERMINAL_STATES.has(s.state) && matches(s));
            const draftSlices = own.filter((s) => s.state === 'Draft' && matches(s));
            const projectSlices = props.slices.filter((s) => s.read_only && matches(s));
            const hasResults = activeSlices.length > 0 || terminalSlices.length > 0 || draftSlices.length > 0 || projectSlices.length > 0;
            return (
              <div className="slice-combo-dropdown" data-testid="slice-selector-options">
                {props.selectedSlice && !sliceFilter && (
                  <button
                    className="slice-combo-option slice-combo-option-clear"
                    onClick={() => {
                      props.onSelectSlice('');
                      setSliceDropOpen(false);
                      setSliceFilter('');
                    }}
                    data-testid="slice-selector-clear"
                  >
                    <span className="slice-combo-name" style={{ fontStyle: 'italic', opacity: 0.7 }}>-- None --</span>
                  </button>
                )}
                {!hasResults && (
                  <div className="slice-combo-empty">No matching slices</div>
                )}
                {activeSlices.length > 0 && (
                  <>
                    <div className="slice-combo-group-label">FABRIC Slices</div>
                    {activeSlices.map((s) => {
                      const isSelected = s.id === props.selectedSlice;
                      const dirtyMark = isSelected && props.dirty ? ' *' : '';
                      return (
                        <button
                          key={s.id || s.name}
                          className={`slice-combo-option ${isSelected ? 'active' : ''}`}
                          data-testid="slice-selector-option"
                          data-slice-id={s.id}
                          data-slice-name={s.name}
                          data-slice-state={s.state}
                          onClick={() => {
                            props.onSelectSlice(s.id);
                            setSliceDropOpen(false);
                            setSliceFilter('');
                          }}
                        >
                          <span className="slice-combo-name">{s.name}</span>
                          <span className={`slice-combo-state ${s.state}`}>{s.state}{dirtyMark}</span>
                        </button>
                      );
                    })}
                  </>
                )}
                {projectSlices.length > 0 && (
                  <>
                    <div className="slice-combo-group-label">Project Members&apos; Slices (read-only)</div>
                    {projectSlices.map((s) => (
                      <button
                        key={s.id}
                        className={`slice-combo-option slice-combo-option-shared ${s.id === props.selectedSlice ? 'active' : ''}`}
                        data-testid="slice-selector-option"
                        data-slice-id={s.id}
                        data-slice-name={s.name}
                        data-slice-state={s.state}
                        data-read-only="true"
                        title={`Owned by ${s.owner_email || 'another project member'}`}
                        onClick={() => {
                          props.onSelectSlice(s.id);
                          setSliceDropOpen(false);
                          setSliceFilter('');
                        }}
                      >
                        <span className="slice-combo-name">
                          {s.name}
                          {s.owner_email && <span className="slice-combo-owner"> \u00B7 {s.owner_email}</span>}
                        </span>
                        <span className={`slice-combo-state ${s.state}`}>{s.state}</span>
                      </button>
                    ))}
                  </>
                )}
                {terminalSlices.length > 0 && (
                  <>
                    <div className="slice-combo-group-label">Terminal Slices</div>
                    {terminalSlices.map((s) => (
                      <button
                        key={s.id || s.name}
                        className={`slice-combo-option slice-combo-option-terminal ${s.has_errors ? 'has-errors' : ''} ${s.id === props.selectedSlice ? 'active' : ''}`}
                        data-testid="slice-selector-option"
                        data-slice-id={s.id}
                        data-slice-name={s.name}
                        data-slice-state={s.state}
                        onClick={() => {
                          props.onSelectSlice(s.id);
                          setSliceDropOpen(false);
                          setSliceFilter('');
                        }}
                      >
                        <span className="slice-combo-name">
                          {s.has_errors && <span className="slice-combo-error-dot" title="This slice has errors" />}
                          {s.name}
                        </span>
                        <span className={`slice-combo-state ${s.has_errors ? 'StableError' : s.state}`}>
                          {s.has_errors ? 'Failed' : s.state}
                        </span>
                      </button>
                    ))}
                  </>
                )}
                {draftSlices.length > 0 && (
                  <>
                    <div className="slice-combo-group-label">Local Drafts</div>
                    {draftSlices.map((s) => (
                      <button
                        key={s.id || s.name}
                        className={`slice-combo-option ${s.id === props.selectedSlice ? 'active' : ''}`}
                        data-testid="slice-selector-option"
                        data-slice-id={s.id}
                        data-slice-name={s.name}
                        data-slice-state={s.state}
                        onClick={() => {
                          props.onSelectSlice(s.id);
                          setSliceDropOpen(false);
                          setSliceFilter('');
                        }}
                      >
                        <span className="slice-combo-name">{s.name}</span>
                        <span className="slice-combo-state Draft">Draft</span>
                      </button>
                    ))}
                  </>
                )}
              </div>
            );
          })()}
        </div>

        <Tooltip text="Create a new empty draft slice">
          <button
            className="toolbar-btn toolbar-btn-new success"
            onClick={() => setCreating(true)}
            disabled={props.loading}
            data-help-id="toolbar.new"
            data-testid="toolbar-new-slice"
          >
            + New
          </button>
        </Tooltip>

        <Tooltip text={readOnly ? readOnlyTip : !canSubmit ? 'No pending changes' : props.sliceValid ? 'Submit slice to FABRIC for provisioning' : 'Slice has validation errors'}>
          <button
            className={`toolbar-btn toolbar-btn-submit ${canSubmit ? (props.sliceValid ? 'success' : 'warning') : 'primary'}`}
            onClick={props.onSubmit}
            disabled={!hasSlice || !canSubmit || props.loading || readOnly}
            data-help-id="toolbar.submit"
            data-testid="toolbar-submit-slice"
          >
            Submit
          </button>
        </Tooltip>

        {props.onRunBootConfig && (
          <Tooltip text={readOnly ? readOnlyTip : 'Run post-boot configuration on all nodes'}>
            <button
              className="toolbar-btn toolbar-btn-boot-config"
              onClick={props.onRunBootConfig}
              disabled={!props.selectedSlice || props.bootConfigRunning || readOnly}
              data-testid="toolbar-run-boot-config"
            >
              {props.bootConfigRunning ? '↻ Running...' : '↻ Boot Config'}
            </button>
          </Tooltip>
        )}

        <Tooltip text={readOnly ? readOnlyTip : isDraft ? "Discard this draft" : "Delete this slice from FABRIC"}>
          <button
            className="toolbar-btn toolbar-btn-delete danger"
            onClick={() => setConfirmingDelete(true)}
            disabled={!hasSlice || props.loading || readOnly}
            data-help-id="toolbar.delete"
            data-testid="toolbar-delete-slice"
          >
            {isDraft ? 'Discard' : 'Delete'}
          </button>
        </Tooltip>

        <Tooltip text={readOnly ? readOnlyTip : 'Clone this slice as a new draft'}>
          <button
            className="toolbar-btn toolbar-btn-clone"
            onClick={() => { setCloneName(`${selectedName}-copy`); setCloning(true); }}
            disabled={!hasSlice || props.loading || readOnly}
            data-help-id="toolbar.clone"
            data-testid="toolbar-clone-slice"
          >
            Clone
          </button>
        </Tooltip>

        {hasSlice && isTerminal && !readOnly && (
          <Tooltip text="Archive this slice (hide from list)">
            <button
              className="toolbar-btn toolbar-btn-archive"
              onClick={() => props.onArchiveSlice?.()}
              disabled={props.loading}
              title="Archive selected terminal slice to storage"
              data-testid="toolbar-archive-slice"
            >
              Archive
            </button>
          </Tooltip>
        )}

        {hasTerminalSlices && (
          <Tooltip text="Archive all Dead/Closing/Error slices">
            <button
              className="toolbar-btn toolbar-btn-archive-all"
              onClick={() => props.onArchiveAllTerminal?.()}
              disabled={props.loading}
              title="Archive all terminal slices to storage"
              data-testid="toolbar-archive-terminal-slices"
            >
              Archive Terminal Slices
            </button>
          </Tooltip>
        )}
      </div>

      {props.sliceState && (
        <span className={`status-badge ${props.hasErrors && isTerminal ? 'StableError' : props.sliceState}`}>
          {props.hasErrors && isTerminal ? 'Failed' : props.sliceState}{props.dirty ? ' *' : ''}
        </span>
      )}

      {hasSlice && props.onSaveSliceTemplate && (
        <Tooltip text="Save current topology as a reusable weave artifact">
          <button
            className="toolbar-btn toolbar-btn-save"
            onClick={props.onSaveSliceTemplate}
            disabled={props.loading}
            data-help-id="toolbar.save-template"
            data-testid="toolbar-save-weave"
          >
            Save Weave
          </button>
        </Tooltip>
      )}

      {hasSlice && props.canSaveExperiment && props.onSaveExperiment && (
        <Tooltip text="Save as a cross-testbed experiment template (FABRIC + Chameleon)">
          <button
            className="toolbar-btn toolbar-btn-experiment"
            onClick={props.onSaveExperiment}
            disabled={props.loading}
            data-testid="toolbar-save-experiment"
          >
            Save Experiment
          </button>
        </Tooltip>
      )}

      <div className="toolbar-spacer" />

      <Tooltip text={props.infraLoaded ? 'Refresh site and link data from FABRIC' : 'Load site and link data from FABRIC'}>
        <button
          className="toolbar-btn toolbar-btn-resources"
          onClick={props.onRefreshTopology}
          disabled={props.infraLoading}
          data-help-id="toolbar.refresh-resources"
          data-testid="toolbar-refresh-resources"
        >
          {props.infraLoading ? '\u21BB Loading Resources...' : props.infraLoaded ? '\u21BB Refresh Resources' : 'Load Resources'}
        </button>
      </Tooltip>

      {/* --- Modal: Confirm Delete --- */}
      {confirmingDelete && (
        <Modal overlayClassName="toolbar-modal-overlay" className="toolbar-modal" onClose={() => setConfirmingDelete(false)} data-testid="slice-delete-modal" aria-labelledby="slice-delete-modal-title">
            <h4 id="slice-delete-modal-title">{isDraft ? 'Discard Draft' : 'Delete Slice'}</h4>
            <p>{isDraft
              ? <>Discard draft <strong>{selectedName}</strong>? This only removes the local draft — nothing has been submitted to FABRIC.</>
              : <>Are you sure you want to delete <strong>{selectedName}</strong>? This cannot be undone.</>
            }</p>
            <div className="toolbar-modal-actions">
              <button onClick={() => setConfirmingDelete(false)} data-testid="slice-delete-cancel">Cancel</button>
              <button className="danger" onClick={handleDeleteConfirm} data-testid="slice-delete-confirm">{isDraft ? 'Discard' : 'Delete'}</button>
            </div>
        </Modal>
      )}

      {/* --- Modal: Create Slice --- */}
      {creating && (
        <Modal overlayClassName="toolbar-modal-overlay" className="toolbar-modal" onClose={() => { setCreating(false); setNewSliceName(''); }} data-testid="slice-create-modal" aria-labelledby="slice-create-modal-title">
            <h4 id="slice-create-modal-title">Create New Slice</h4>
            <p>Enter a name for the new draft slice.</p>
            <input
              type="text"
              className="toolbar-modal-input"
              placeholder="Slice name..."
              value={newSliceName}
              aria-label="New slice name"
              data-testid="slice-create-name"
              onChange={(e) => setNewSliceName(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleCreate()}
              autoFocus
            />
            <div className="toolbar-modal-actions">
              <button onClick={() => { setCreating(false); setNewSliceName(''); }} data-testid="slice-create-cancel">Cancel</button>
              <button className="success" onClick={handleCreate} disabled={!newSliceName.trim()} data-testid="slice-create-confirm">Create</button>
            </div>
        </Modal>
      )}

      {/* --- Modal: Clone Slice --- */}
      {cloning && (
        <Modal overlayClassName="toolbar-modal-overlay" className="toolbar-modal" onClose={() => { setCloning(false); setCloneName(''); }} data-testid="slice-clone-modal" aria-labelledby="slice-clone-modal-title">
            <h4 id="slice-clone-modal-title">Clone Slice</h4>
            <p>Enter a name for the cloned draft slice.</p>
            <input
              type="text"
              className="toolbar-modal-input"
              placeholder="New slice name..."
              value={cloneName}
              aria-label="Cloned slice name"
              data-testid="slice-clone-name"
              onChange={(e) => setCloneName(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleClone()}
              autoFocus
            />
            <div className="toolbar-modal-actions">
              <button onClick={() => { setCloning(false); setCloneName(''); }} data-testid="slice-clone-cancel">Cancel</button>
              <button className="success" onClick={handleClone} disabled={!cloneName.trim()} data-testid="slice-clone-confirm">Clone</button>
            </div>
        </Modal>
      )}

    </div>
  );
});
