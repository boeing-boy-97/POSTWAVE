// Labels and badge colours for provider states shown on the owner-only Provider Setup page.
// Pure functions only. The server derives every state. The UI never invents one.

export type ProviderState =
  | 'NOT_IMPLEMENTED'
  | 'NOT_CONFIGURED'
  | 'NOT_REGISTERED'
  | 'UNVERIFIED'
  | 'AWAITING_APPROVAL'
  | 'DEVELOPMENT_ONLY'
  | 'READY_FOR_TESTING'
  | 'READY_FOR_PRODUCTION'
  | 'TEMPORARILY_UNAVAILABLE';

export type BadgeVariant = 'emerald' | 'amber' | 'blue' | 'rose' | 'slate' | 'pink' | 'indigo';

const LABELS: Record<ProviderState, string> = {
  NOT_IMPLEMENTED: 'Not implemented',
  NOT_CONFIGURED: 'Not configured',
  NOT_REGISTERED: 'Credentials set, connector not registered',
  UNVERIFIED: 'Unverified',
  AWAITING_APPROVAL: 'Awaiting approval',
  DEVELOPMENT_ONLY: 'Development only',
  READY_FOR_TESTING: 'Ready for testing',
  READY_FOR_PRODUCTION: 'Ready for production',
  TEMPORARILY_UNAVAILABLE: 'Temporarily unavailable',
};

const VARIANTS: Record<ProviderState, BadgeVariant> = {
  NOT_IMPLEMENTED: 'slate',
  NOT_CONFIGURED: 'slate',
  NOT_REGISTERED: 'rose',
  UNVERIFIED: 'amber',
  AWAITING_APPROVAL: 'amber',
  DEVELOPMENT_ONLY: 'blue',
  READY_FOR_TESTING: 'indigo',
  READY_FOR_PRODUCTION: 'emerald',
  TEMPORARILY_UNAVAILABLE: 'rose',
};

const KNOWN = new Set<string>(Object.keys(LABELS));

export function isProviderState(value: string): value is ProviderState {
  return KNOWN.has(value);
}

// An unknown value from the server is shown as-is, never mapped to a success state.
export function providerStateLabel(state: string): string {
  return isProviderState(state) ? LABELS[state] : state;
}

export function providerStateVariant(state: string): BadgeVariant {
  return isProviderState(state) ? VARIANTS[state] : 'rose';
}
