/**
 * The stand document this cockpit is on: open one, save the cockpit into it,
 * share it, cut a named release ("TRR rev B"), or carry it to another server as
 * one file (Export / Import, backend/bundle.py).
 *
 * The dialog, the checkout and the store are pid-designer's own
 * (lib/stardesign-ui, lib/stardesign), so sharing works here exactly as it does
 * there. What differs is what "save" means: a stand is the cockpit's
 * configuration -- drawing, engine, settings, hookup, where the knobs sit --
 * and saving is a deliberate act, not an autosave of a stand that changes
 * every tick.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError,
  ChangeModal,
  CheckoutControl,
  CheckoutLostDialog,
  btn,
  keyOf,
  primaryBtn,
  refOf,
  relativeTime,
  useTeamDesigns,
  type DesignMeta,
  type DocRef,
} from '@stardesign-ui';
import { exportStand, saveBundle, standApi } from '../stands';
import { useStand } from '../stand';

export function StandBar() {
  const { standDoc, openStand, closeStand, snapshot, checkout, locked, changed, artifacts, where, leaveFor, importStandFile } =
    useStand();
  // With no stand document open, the button names what is running: the
  // featured stand on a fresh browser read "Unsaved stand" on every tab,
  // which looks like work at risk. "Unsaved changes" once the operator has
  // changed a setting or a knob.
  const drawing = artifacts.find((a) => a.kind === 'diagram' && a.id === where.diagram);
  const engine = artifacts.find((a) => a.kind === 'engine' && a.id === where.engine);
  const featured = Boolean(drawing?.featured) && (!engine || Boolean(engine.featured));
  const running = drawing ? drawing.name : 'No stand';
  const shown = standDoc ? standDoc.name : changed ? 'Unsaved changes' : running;
  const [documents, setDocuments] = useState<DesignMeta[]>([]);
  const [picking, setPicking] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [menu, setMenu] = useState(false);
  const [label, setLabel] = useState('');
  const [saved, setSaved] = useState('');
  const [error, setError] = useState('');
  // What an import did that the person should know (a matched drawing, a
  // state table carried as the stand's own): said once, not an error.
  const [notice, setNotice] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);
  // The ⋯ menu closes as a menu does: on Escape, on a click anywhere else,
  // and before the stand picker opens -- it stayed up over the picker.
  const menuRef = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!menu) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenu(false);
    };
    const onDown = (e: PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenu(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('pointerdown', onDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('pointerdown', onDown);
    };
  }, [menu]);

  const ref: DocRef | null = standDoc?.ref ?? null;

  const list = useCallback(async () => {
    try {
      setDocuments(await standApi.list());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void list();
  }, [list]);

  // The team's stands: the main one, the STAR set and asking to edit
  // (lib/stardesign-ui useTeamDesigns), as in EngineDesign and star-openrocket.
  const team = useTeamDesigns(standApi, list);

  const act = async (work: () => Promise<unknown>) => {
    setError('');
    try {
      await work();
    } catch (e) {
      // Somebody else has it now: say so the way pid-designer does.
      if (e instanceof ApiError && e.status === 423) checkout.lost();
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  // Saving needs the stand taken, as an edit does: Save used to take it
  // silently and overwrite whatever its holder had just saved.
  const save = () =>
    act(async () => {
      if (!ref || !checkout.held) return;
      await standApi.autosave(ref, await snapshot());
      setSaved(new Date().toISOString());
    });

  const release = () =>
    act(async () => {
      if (!ref || !label.trim() || !checkout.held) return;
      await standApi.createRelease(ref, label.trim(), await snapshot());
      setReleasing(false);
      setLabel('');
      setSaved(new Date().toISOString());
    });

  // A stand as one file: the open stand, or the console's unsaved set-up.
  const exportBundle = () =>
    act(async () => {
      setMenu(false);
      saveBundle(await exportStand(standDoc?.name ?? running, await snapshot()));
    });

  // A bundle becomes a stand document of this person's, opened and taken.
  const importBundle = (file: File) =>
    act(async () => {
      setNotice('');
      const note = await importStandFile(file);
      await list();
      setNotice(note);
    });

  const item =
    'px-3 py-1.5 text-left text-[12px] text-[var(--ink-2)] hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--ink)] disabled:text-[var(--ink-4)]';
  const carryItems = (
    <>
      <button
        role="menuitem"
        className={item}
        onClick={() => void exportBundle()}
        title="Save this stand as one file: the drawing, the engine and its card, the state table, the drawing's overrides, every setting, the hookup and the knobs. Another Hotbench opens it with Import."
      >
        Export stand…
      </button>
      <button
        role="menuitem"
        className={item}
        onClick={() => {
          setMenu(false);
          fileRef.current?.click();
        }}
        title="Open a stand exported from any Hotbench (*.hotbench.json). Its drawing, engine and the rest come into this library, and it becomes a stand of yours."
      >
        Import stand…
      </button>
    </>
  );

  return (
    // The last thing in the header to give way (TopBar): its name, then the
    // checkout, clipped, before the ENG ABORT beside it moves off screen.
    <div className="relative flex min-w-0 items-center gap-2 whitespace-nowrap font-mono text-[12px]">
      <input
        ref={fileRef}
        type="file"
        accept=".json,application/json"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = '';
          // Opening it starts a fresh stand: past Idle, that is asked first.
          if (file) leaveFor(`Import ${file.name} and open it?`, 'Import and open', () => void importBundle(file));
        }}
      />
      <button
        className={`${btn} min-w-[3.5rem] max-w-[150px] truncate min-[1600px]:max-w-[240px]`}
        onClick={() => { void list(); setMenu(false); setPicking(true); }}
        title={
          standDoc
            ? `Stand: ${standDoc.name}. A stand is the whole set-up as one shared, versioned document: drawing, engine, every setting, the hookup and the knobs. Click to open, create, share or copy one.`
            : changed
              ? `${running}${engine ? ` with ${engine.name}` : ''}, changed since it opened and not saved as a stand. Click to save this set-up as a stand to share it, or to open one.`
              : `${running}${engine ? ` with ${engine.name}` : ''}${featured ? ', the featured stand' : ''}, as it opened. Click to open a saved stand, or save this set-up as one to share it.`
        }
      >
        {shown}
      </button>
      {standDoc && (
        <>
          {/* The checkout says "Read only" itself; the hover says what that
              covers -- running the stand never is. */}
          <span
            className="min-w-0 overflow-hidden"
            title={
              locked
                ? 'Read only: configuration, knobs, the hookup, the drawing and the engine are the stand\'s; take it to change them. States, valves, T-0 and Fire are operating it, and are never locked.'
                : undefined
            }
          >
            <CheckoutControl checkout={checkout} noun="stand" />
          </span>
          <button
            className={primaryBtn}
            onClick={() => void save()}
            disabled={checkout.busy || !checkout.held}
            title={
              checkout.held
                ? "Write the cockpit's drawing, engine, settings, hookup and knobs into this stand"
                : 'Take the stand to save it'
            }
          >
            Save
          </button>
          {releasing ? (
            <span className="flex items-center gap-1">
              <input
                autoFocus
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void release();
                  if (e.key === 'Escape') setReleasing(false);
                }}
                placeholder="TRR rev B"
                className="w-32 border border-gray-700 bg-black px-2 py-0.5 text-[12px] text-gray-200"
              />
              <button className={btn} onClick={() => void release()} disabled={!label.trim()}>
                Save release
              </button>
            </span>
          ) : (
            <span className="relative" ref={menuRef}>
              <button
                className={btn}
                onClick={() => setMenu((m) => !m)}
                aria-haspopup="menu"
                aria-expanded={menu}
                title="More: save a release, export or import a stand, leave the stand"
              >
                ⋯
              </button>
              {menu && (
                <span
                  role="menu"
                  className="absolute right-0 top-full z-40 mt-1 flex min-w-[200px] flex-col border border-[var(--line-strong)] bg-black py-1"
                  onMouseLeave={() => setMenu(false)}
                >
                  <button
                    role="menuitem"
                    className="px-3 py-1.5 text-left text-[12px] text-[var(--ink-2)] hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--ink)] disabled:text-[var(--ink-4)]"
                    onClick={() => {
                      setMenu(false);
                      setReleasing(true);
                    }}
                    disabled={!checkout.held}
                    title={checkout.held ? 'Freeze the cockpit as a named, immutable version of this stand' : 'Take the stand to save a release'}
                  >
                    Save as release…
                  </button>
                  {carryItems}
                  <button
                    role="menuitem"
                    className={item}
                    onClick={() => {
                      setMenu(false);
                      closeStand();
                    }}
                    title="Leave the stand. The cockpit keeps its drawing, engine, settings and knobs, unsaved."
                  >
                    Close stand
                  </button>
                </span>
              )}
            </span>
          )}
          {saved && <span className="text-gray-500" title={saved}>saved {relativeTime(saved)}</span>}
          <CheckoutLostDialog checkout={checkout} noun="stand" name={standDoc.name} />
        </>
      )}
      {!standDoc && (
        <span className="relative" ref={menuRef}>
          <button
            className={btn}
            onClick={() => setMenu((m) => !m)}
            aria-haspopup="menu"
            aria-expanded={menu}
            title="Export this set-up as a stand file, or import one"
          >
            ⋯
          </button>
          {menu && (
            <span
              role="menu"
              className="absolute right-0 top-full z-40 mt-1 flex min-w-[200px] flex-col border border-[var(--line-strong)] bg-black py-1"
              onMouseLeave={() => setMenu(false)}
            >
              {carryItems}
            </span>
          )}
        </span>
      )}
      {notice && !error && (
        <span className="max-w-[260px] truncate text-[var(--ink-3)]" title={notice}>
          {notice}
        </span>
      )}
      {error && (
        <span className="max-w-[260px] truncate text-red-400" title={error}>
          {error}
        </span>
      )}
      {picking && (
        <ChangeModal
          open={picking}
          api={standApi}
          noun="stand"
          onClose={() => setPicking(false)}
          documents={documents}
          activeKey={ref ? keyOf(ref) : null}
          onSelect={(r) => {
            setPicking(false);
            const meta = documents.find((d) => keyOf(refOf(d)) === keyOf(r));
            const name = meta?.name ?? r.id;
            leaveFor(`Open the stand ${name}?`, 'Open', () => void act(() => openStand(r, name)));
          }}
          // Saved as a stand, the cockpit opens it on a fresh session (the
          // server has no way yet to put a stand on a running one): past
          // Idle, asked first.
          onCreate={async (name) => {
            setPicking(false);
            leaveFor(`Save this set-up as the stand ${name} and open it?`, 'Save and open', () =>
              void act(async () => {
                const made = await standApi.create(name, await snapshot());
                await list();
                await openStand(refOf({ ...made, mine: true }), made.name, true);
              }),
            );
          }}
          onRename={(r, name) => act(async () => { await standApi.rename(r, name); await list(); })}
          onShare={(r, emails) => act(async () => { await standApi.share(r, emails); await list(); })}
          onLeave={(r) => act(async () => { await standApi.leave(r); await list(); })}
          onCopy={(r) => act(async () => { await standApi.copy(r); await list(); })}
          featured={team.featured}
          onFeature={team.onFeature}
          curated={team.curated}
        />
      )}
    </div>
  );
}
