import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

it.each(['', 'abc', '9998oops', '1.2', '-1', '0', '65536'])(
  'refuses ACTUATOR_SERVICE_PORT=%j at startup',
  async (value) => {
    vi.stubEnv('ACTUATOR_SERVICE_PORT', value);
    await expect(import('../sequencer-client.js')).rejects.toThrow(/ACTUATOR_SERVICE_PORT/);
  },
);

it.each([[undefined, 9998], ['1', 1], ['65535', 65535]] as const)(
  'loads ACTUATOR_SERVICE_PORT=%j as %i',
  async (value, port) => {
    vi.stubEnv('ACTUATOR_SERVICE_PORT', value);
    expect((await import('../sequencer-client.js')).SEQUENCER_PORT).toBe(port);
  },
);
