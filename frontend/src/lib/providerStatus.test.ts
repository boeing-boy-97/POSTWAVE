// Mock unit tests. They use fixed state values and make no network calls.
import { describe, expect, it } from 'vitest';
import { isProviderState, providerStateLabel, providerStateVariant } from './providerStatus';

describe('provider state labels', () => {
  it('labels every server state with a human-readable phrase', () => {
    const states = [
      'NOT_IMPLEMENTED',
      'NOT_CONFIGURED',
      'NOT_REGISTERED',
      'UNVERIFIED',
      'AWAITING_APPROVAL',
      'DEVELOPMENT_ONLY',
      'READY_FOR_TESTING',
      'READY_FOR_PRODUCTION',
      'TEMPORARILY_UNAVAILABLE',
    ];
    for (const s of states) {
      expect(isProviderState(s)).toBe(true);
      expect(providerStateLabel(s)).not.toBe(s);
    }
  });

  it('never shows an unknown state as ready or successful', () => {
    expect(isProviderState('CONNECTED_LIVE')).toBe(false);
    expect(providerStateLabel('CONNECTED_LIVE')).toBe('CONNECTED_LIVE');
    expect(providerStateVariant('CONNECTED_LIVE')).toBe('rose');
  });

  it('uses green only for ready-for-production', () => {
    expect(providerStateVariant('READY_FOR_PRODUCTION')).toBe('emerald');
    expect(providerStateVariant('READY_FOR_TESTING')).not.toBe('emerald');
    expect(providerStateVariant('UNVERIFIED')).toBe('amber');
  });
});
