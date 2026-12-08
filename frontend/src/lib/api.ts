/**
 * Web client for the FastAPI backend.
 *
 * Workspace-scoped resources (accounts, posts) are called under /api/workspaces/{id}/...
 * Library resources (brand, templates, campaigns, analytics, AI, uploads) are per user.
 * Responses are mapped to the shapes the UI components already use.
 */

import { clearStoredToken, getStoredToken } from './session';

const API_BASE = '/api';

/** An error from the API with its HTTP status. The status is used for control flow only, never shown. */
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function authHeaders(): Record<string, string> {
  const token = getStoredToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/**
 * Messages a user can act on. Server internals, status codes and provider details are never shown;
 * the raw status goes to the console for debugging only.
 */
export function describeFailure(status: number, body: unknown, fallback: string, isJson: boolean): string {
  if (isJson && body && typeof (body as { error?: unknown }).error === 'string') {
    return (body as { error: string }).error;
  }
  if (status === 404) {
    return 'That page or service is not available right now. Please refresh and try again.';
  }
  if (status >= 500) {
    return 'The service is temporarily unavailable. Please try again shortly.';
  }
  if (status === 429) {
    return 'Too many attempts. Please wait a moment and try again.';
  }
  return fallback;
}

/** Friendly wording for account health codes from the server. Unknown codes get a generic message. */
export function describeAccountIssue(code: string | null | undefined): string | null {
  if (!code) return null;
  const messages: Record<string, string> = {
    TOKEN_EXPIRED: 'Permission expired. Reconnect this account to keep publishing.',
    TOKEN_UNREADABLE: 'Stored permission could not be read. Reconnect this account.',
    ACCOUNT_DISCONNECTED: 'This account was disconnected.',
    ACCOUNT_NOT_CONNECTED: 'This account is not connected. Reconnect it to publish.',
    RATE_LIMITED: 'The platform is limiting requests right now. Publishing will resume automatically.',
    PROVIDER_UNAVAILABLE: 'The platform is temporarily unavailable.',
  };
  return messages[code] ?? 'This account needs attention. Reconnect it if publishing fails.';
}

async function request(
  path: string,
  init: RequestInit = {},
  fallback = 'Request failed',
  timeoutMs?: number,
): Promise<any> {
  const headers: Record<string, string> = { ...authHeaders(), ...((init.headers as Record<string, string>) || {}) };
  if (init.body && !(init.body instanceof FormData)) headers['Content-Type'] = 'application/json';
  const controller = new AbortController();
  const timer = timeoutMs ? setTimeout(() => controller.abort(), timeoutMs) : undefined;
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...init, headers, signal: controller.signal });
  } catch {
    throw new Error('Could not reach the server. Check your connection and try again.');
  } finally {
    if (timer) clearTimeout(timer);
  }
  const text = await res.text();
  const contentType = res.headers.get('content-type') || '';
  const isJson = contentType.includes('application/json');
  let json: any = {};
  if (isJson && text) {
    try {
      json = JSON.parse(text);
    } catch {
      json = {};
    }
  }
  if (!res.ok) {
    // An expired or revoked session must sign the user out, not leave stale screens behind.
    if (res.status === 401 && getStoredToken()) {
      clearStoredToken();
      window.dispatchEvent(new Event('postwave:session-expired'));
    }
    throw new ApiError(describeFailure(res.status, json, fallback, isJson), res.status);
  }
  return json;
}

const json = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) });

// Workspace resolution: the first workspace the user belongs to (owner first, as returned by the API).
let workspaceCache: { token: string; id: string } | null = null;

async function workspaceId(): Promise<string> {
  const token = getStoredToken() || '';
  if (workspaceCache && workspaceCache.token === token) return workspaceCache.id;
  const list = await request('/workspaces', {}, 'Failed to load workspaces');
  if (!Array.isArray(list) || list.length === 0) throw new Error('No workspace is available for this account.');
  workspaceCache = { token, id: list[0].id };
  return list[0].id;
}

function mapAccount(a: any) {
  return {
    id: a.id,
    platform: a.platform,
    accountName: a.display_name,
    accountHandle: a.handle ?? '',
    // Only what the platform returned. Follower counts are not shown because they are not returned.
    accountType: a.account_type ?? null,
    // The UI shows an "expired" state for accounts that need the user to reconnect.
    status: a.status === 'ACTION_REQUIRED' ? 'EXPIRED' : a.status,
    // Only the user-facing message leaves this client mapping; the raw code is not kept.
    issue: describeAccountIssue(a.last_error_code),
  };
}

function mapPost(p: any, accountsById: Map<string, any>) {
  const targets = (p.target_account_ids || [])
    .map((id: string) => accountsById.get(id))
    .filter(Boolean);
  return {
    id: p.id,
    status: p.status,
    content: p.body,
    timezone: p.timezone,
    scheduledAt: p.scheduled_at,
    publishedAt: p.published_at,
    // Already a plain-language summary written by the server (no IDs or internal codes).
    failureReason: p.failure_summary,
    latestVersionNumber: p.latest_version_number,
    approvedVersionNumber: p.approved_version_number,
    createdAt: p.created_at,
    // Media is not stored by the post model yet, so there are no attachments.
    mediaUrls: [] as string[],
    platforms: [...new Set(targets.map((a: any) => a.platform))],
    // Per-target delivery status is not exposed on the post yet, so it is left unset.
    postAccounts: targets.map((a: any) => ({
      id: a.id,
      platform: a.platform,
      status: undefined,
      account: { accountName: a.accountName, accountHandle: a.accountHandle },
    })),
  };
}

async function accountsMap(wsId: string): Promise<Map<string, any>> {
  const rows = await request(`/workspaces/${wsId}/accounts`, {}, 'Failed to fetch accounts');
  return new Map(rows.map((a: any) => [a.id, mapAccount(a)]));
}

export const api = {
  // Authentication
  async signup(payload: { name: string; email: string; password: string }) {
    return request('/auth/signup', json(payload), 'Failed to sign up');
  },

  async signin(payload: { email: string; password: string }) {
    return request('/auth/signin', json(payload), 'Failed to sign in');
  },

  // Exchanges a Firebase ID token (verified by the server) for the app's session token.
  async firebaseSignIn(idToken: string) {
    return request('/auth/firebase', json({ idToken }), 'Failed to sign in');
  },

  // Which sign-in options the backend offers. Booleans only; no client IDs or secrets reach the browser.
  async getAuthProviders(): Promise<{ password: boolean; google: boolean; firebase: boolean }> {
    return request('/auth/providers', {}, 'Failed to load sign-in options');
  },

  /** Which platforms the server can connect right now. Connectable is empty until credentials exist. */
  /** Owner-only. Resolves for platform owners; rejects with a 403 for everyone else. */
  async getProviderStatus(): Promise<{ providers: any[]; generated_at: string }> {
    return request('/platform-owner/providers', {}, 'Failed to load provider status');
  },

  async getPlatforms(): Promise<{ all: string[]; connectable: string[] }> {
    return request('/platforms', {}, 'Failed to load platforms');
  },

  async getMe() {
    // Bounded, so a sleeping or unreachable server cannot leave the page on its loading screen forever.
    const res = await request('/auth/me', {}, 'Failed to fetch user session', 15_000);
    return res.user;
  },

  // Accounts (connected only through official OAuth; there is no manual entry)
  async getAccounts() {
    const wsId = await workspaceId();
    const rows = await request(`/workspaces/${wsId}/accounts`, {}, 'Failed to fetch accounts');
    return rows.map(mapAccount);
  },

  /** Starts the official OAuth flow for a platform and sends the browser to the provider. */
  async startAccountConnection(platform: string) {
    const wsId = await workspaceId();
    const res = await request(`/workspaces/${wsId}/accounts/${platform}/connect`, { method: 'POST' }, 'Failed to start connection');
    window.location.href = res.authorization_url;
  },

  async disconnectAccount(id: string) {
    const wsId = await workspaceId();
    return request(`/workspaces/${wsId}/accounts/${id}/disconnect`, { method: 'POST' }, 'Failed to disconnect account');
  },

  // Posts
  async getPosts(status?: string, platform?: string, search?: string) {
    const wsId = await workspaceId();
    const [rows, accounts] = await Promise.all([
      request(`/workspaces/${wsId}/posts`, {}, 'Failed to fetch posts'),
      accountsMap(wsId),
    ]);
    let posts = rows.map((p: any) => mapPost(p, accounts));
    if (status && status !== 'ALL' && status !== 'all') posts = posts.filter((p: any) => p.status === status);
    if (platform && platform !== 'ALL' && platform !== 'all') {
      posts = posts.filter((p: any) => p.platforms.includes(platform));
    }
    if (search) {
      const q = search.toLowerCase();
      posts = posts.filter((p: any) => (p.content || '').toLowerCase().includes(q));
    }
    return posts;
  },

  async getPostById(id: string) {
    const wsId = await workspaceId();
    const [p, accounts] = await Promise.all([
      request(`/workspaces/${wsId}/posts/${id}`, {}, 'Failed to fetch post'),
      accountsMap(wsId),
    ]);
    return mapPost(p, accounts);
  },

  /** Creates a draft. When submit is true, the draft is then sent for approval. */
  async createPost(payload: {
    content: string;
    accountIds: string[];
    timezone?: string;
    submit?: boolean;
    mediaUrl?: string | null;
    /** Optional caption per backend platform key (e.g. { X: "..." }). Omitted destinations use `content`. */
    platformBodies?: Record<string, string>;
  }) {
    const wsId = await workspaceId();
    const hasCaptions = !!payload.platformBodies && Object.keys(payload.platformBodies).length > 0;
    const created = await request(
      `/workspaces/${wsId}/posts`,
      json({
        body: payload.content,
        account_ids: payload.accountIds,
        timezone: payload.timezone || 'UTC',
        media_url: payload.mediaUrl || null,
        ...(hasCaptions ? { platform_bodies: payload.platformBodies } : {}),
      }),
      'Failed to create post',
    );
    let post = created;
    if (payload.submit) {
      post = await request(`/workspaces/${wsId}/posts/${created.id}/submit`, { method: 'POST' }, 'Failed to submit for approval');
    }
    return mapPost(post, await accountsMap(wsId));
  },

  /** Sends the latest version of a draft for approval. */
  async submitPost(id: string) {
    const wsId = await workspaceId();
    const p = await request(`/workspaces/${wsId}/posts/${id}/submit`, { method: 'POST' }, 'Failed to submit for approval');
    return mapPost(p, await accountsMap(wsId));
  },

  /** Approves the given version (owners and admins only; the server enforces this). */
  async approvePost(id: string, versionNumber: number) {
    const wsId = await workspaceId();
    const p = await request(`/workspaces/${wsId}/posts/${id}/approve`, json({ version_number: versionNumber }), 'Failed to approve post');
    return mapPost(p, await accountsMap(wsId));
  },

  async schedulePost(id: string, scheduledAtIso: string) {
    const wsId = await workspaceId();
    const p = await request(`/workspaces/${wsId}/posts/${id}/schedule`, json({ scheduled_at: scheduledAtIso }), 'Failed to schedule post');
    return mapPost(p, await accountsMap(wsId));
  },

  async publishPostNow(id: string) {
    const wsId = await workspaceId();
    const p = await request(`/workspaces/${wsId}/posts/${id}/publish-now`, { method: 'POST' }, 'Failed to publish post immediately');
    return mapPost(p, await accountsMap(wsId));
  },

  async cancelPost(id: string) {
    const wsId = await workspaceId();
    const p = await request(`/workspaces/${wsId}/posts/${id}/cancel`, { method: 'POST' }, 'Failed to cancel post');
    return mapPost(p, await accountsMap(wsId));
  },

  /** Retries a failed or partially published post. Uses the approved version; the server re-checks state. */
  async retryPost(id: string) {
    return this.publishPostNow(id);
  },

  // Brand Memory
  async getBrandDocs() {
    return request('/brand', {}, 'Failed to fetch brand documents');
  },

  async createBrandDoc(payload: { title: string; docType: string; content: string; summary?: string; tags?: string[] }) {
    const res = await request('/brand', json(payload), 'Failed to ingest brand document');
    return res.data;
  },

  async updateBrandVoice(brandVoice: string) {
    return request('/brand/voice', { method: 'PUT', body: JSON.stringify({ brandVoice }) }, 'Failed to update brand voice');
  },

  async deleteBrandDoc(id: string) {
    return request(`/brand/${id}`, { method: 'DELETE' }, 'Failed to delete document');
  },

  // Campaigns Studio
  async getCampaigns() {
    return (await request('/campaigns', {}, 'Failed to fetch campaigns')).data;
  },

  async generateCampaign(payload: { name: string; objective: string; durationDays: number; targetPlatforms: string[] }) {
    return (await request('/campaigns/generate', json(payload), 'Failed to generate campaign')).data;
  },

  /** Creates drafts for the approval queue. Nothing is scheduled directly. */
  async approveScheduleCampaign(id: string) {
    return request(`/campaigns/${id}/approve-schedule`, { method: 'POST' }, 'Failed to submit campaign for approval');
  },

  async deleteCampaign(id: string) {
    return request(`/campaigns/${id}`, { method: 'DELETE' }, 'Failed to delete campaign');
  },

  // Templates
  async getTemplates() {
    return (await request('/templates', {}, 'Failed to fetch templates')).data;
  },

  async createTemplate(payload: { title: string; content: string; mediaUrls?: string[]; platforms?: string[] }) {
    return (await request('/templates', json(payload), 'Failed to create template')).data;
  },

  async deleteTemplate(id: string) {
    return request(`/templates/${id}`, { method: 'DELETE' }, 'Failed to delete template');
  },

  // Analytics (real counts; engagement metrics are null until provider analytics exist)
  async getAnalytics() {
    return (await request('/analytics', {}, 'Failed to fetch analytics')).data;
  },

  // AI Content
  async generateAIContent(payload: { topic: string; platform?: string; tone?: string; targetAudience?: string; additionalInstructions?: string }) {
    return (await request('/ai/generate', json(payload), 'Failed to generate AI content')).data;
  },

  async adaptAllPlatforms(masterContent: string) {
    return (await request('/ai/adapt-all', json({ masterContent }), 'Failed to adapt content across platforms')).data;
  },

  // Media
  async getStockPresets() {
    return (await request('/upload/presets', {}, 'Failed to fetch stock presets')).data;
  },

  /** Uploads into the current workspace's media library. Returns the file URL and the library asset id. */
  async uploadMedia(file: File) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('workspace_id', await workspaceId());
    const res = await request('/upload', { method: 'POST', body: formData }, 'Failed to upload media');
    return res.url;
  },

  async getMediaLibrary(): Promise<any[]> {
    const wsId = await workspaceId();
    return (await request(`/workspaces/${wsId}/media`, {}, 'Failed to load media library')).assets;
  },

  async deleteMedia(assetId: string) {
    const wsId = await workspaceId();
    return request(`/workspaces/${wsId}/media/${assetId}`, { method: 'DELETE' }, 'Failed to delete media');
  },
};
