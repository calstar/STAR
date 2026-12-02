import { describe, expect, it, vi } from 'vitest';
import { deleteRun, fixed } from './api';

describe('a number on the screen', () => {
  it('reads with its places and thousands grouped, and a vented zero as 0', () => {
    expect(fixed(4514.66, 1)).toBe('4,514.7');
    expect(fixed(-0.04, 1)).toBe('0.0');
  });

  it('shows a value it does not have as a dash, never "NaN"', () => {
    // The Study table printed NaN in the impulse, thrust and O/F of a case that
    // failed (its outcome is {}), beside cells of the same row reading "–".
    expect(fixed(NaN, 0)).toBe('–');
    expect(fixed(Infinity, 3)).toBe('–');
    expect(fixed(undefined as unknown as number, 0)).toBe('–');
  });
});

describe('deleting a run', () => {
  it('sends DELETE for that run with its owner encoded', async () => {
    const f = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ deleted: 'r 1' }) });
    vi.stubGlobal('fetch', f);
    await deleteRun('r 1', 'a@b.c');
    vi.unstubAllGlobals();
    expect(f).toHaveBeenCalledWith('/api/twin/runs/r%201?owner=a%40b.c', { method: 'DELETE' });
  });
});
