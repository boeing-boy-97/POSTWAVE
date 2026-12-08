import React, { useState, useEffect } from 'react';
import {
  Users2,
  Instagram,
  Linkedin,
  Twitter,
  Youtube,
  Facebook,
  CheckCircle2,
  AlertCircle,
  Plus,
  Trash2,
  Globe,
  MessageSquare,
  Share2,
  RefreshCw
} from 'lucide-react';
import { api } from '../../lib/api';
import { describeAccountType, describeConnectResult } from '../../lib/accountMessages';
import { useToast } from '../ui/Toast';
import { PageHeader } from '../layout/PageHeader';
import { Button } from '../ui/Button';
import { Badge } from '../ui/Badge';
import { Modal } from '../ui/Modal';
import { EmptyState } from '../ui/EmptyState';

const PLATFORM_DIRECTORY = [
  { id: 'INSTAGRAM', name: 'Instagram', icon: Instagram, color: 'text-pink-600', bg: 'bg-pink-50 border-pink-200' },
  { id: 'FACEBOOK', name: 'Facebook Pages', icon: Facebook, color: 'text-blue-700', bg: 'bg-blue-50 border-blue-200' },
  { id: 'LINKEDIN', name: 'LinkedIn', icon: Linkedin, color: 'text-blue-600', bg: 'bg-blue-50 border-blue-200' },
  { id: 'X', name: 'X (Twitter)', icon: Twitter, color: 'text-slate-900', bg: 'bg-slate-100 border-slate-300' },
  { id: 'YOUTUBE', name: 'YouTube', icon: Youtube, color: 'text-rose-600', bg: 'bg-rose-50 border-rose-200' },
  { id: 'TIKTOK', name: 'TikTok', icon: Share2, color: 'text-slate-800', bg: 'bg-slate-50 border-slate-200' },
  { id: 'BLUESKY', name: 'Bluesky', icon: Globe, color: 'text-sky-600', bg: 'bg-sky-50 border-sky-200' },
  { id: 'MASTODON', name: 'Mastodon', icon: MessageSquare, color: 'text-violet-600', bg: 'bg-violet-50 border-violet-200' },
];

const platformName = (id: string) => PLATFORM_DIRECTORY.find((p) => p.id === id)?.name ?? id;

export const AccountsView: React.FC = () => {
  const { addToast } = useToast();
  const [accounts, setAccounts] = useState<any[]>([]);
  const [connectable, setConnectable] = useState<string[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [showConnectModal, setShowConnectModal] = useState(false);
  const [connectPlatform, setConnectPlatform] = useState<string>('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    fetchAccounts();
    api
      .getPlatforms()
      .then((res) => setConnectable(res.connectable || []))
      .catch(() => setConnectable([]));

    // The OAuth callback returns here with the outcome. The server only redirects after it confirmed the account.
    const params = new URLSearchParams(window.location.search);
    const status = params.get('status');
    const platform = params.get('platform');
    if (status && platform) {
      const message = describeConnectResult(status, params.get('reason'));
      if (message) addToast(message, status === 'connected' ? 'success' : 'error');
      window.history.replaceState(null, '', window.location.pathname);
    }
  }, []);

  const fetchAccounts = async () => {
    setLoading(true);
    try {
      const data = await api.getAccounts();
      setAccounts(data || []);
    } catch (err: any) {
      addToast(err.message || 'Failed to load accounts', 'error');
    } finally {
      setLoading(false);
    }
  };

  // Only platforms the server reports as connectable can start OAuth. Others show "Not available yet".
  const canConnect = (platform: string) => (connectable ?? []).includes(platform);
  const connectableOptions = PLATFORM_DIRECTORY.filter((p) => canConnect(p.id));

  const openConnect = (platform?: string) => {
    const first = platform && canConnect(platform) ? platform : connectableOptions[0]?.id ?? '';
    setConnectPlatform(first);
    setShowConnectModal(true);
  };

  const handleConnect = async (platform: string) => {
    if (!platform) return;
    setSubmitting(true);
    try {
      // Redirects to the provider's consent page. The server stores the account after the official callback.
      await api.startAccountConnection(platform);
    } catch (err: any) {
      addToast(err.message || 'Failed to start connection', 'error');
      setSubmitting(false);
    }
  };

  const handleDisconnect = async (id: string, name: string) => {
    if (!window.confirm(`Disconnect ${name}? Posts that target this account cannot be published until you reconnect it.`)) {
      return;
    }
    try {
      await api.disconnectAccount(id);
      addToast(`Disconnected ${name}`, 'info');
      fetchAccounts();
    } catch (err: any) {
      addToast(err.message || 'Failed to disconnect account', 'error');
    }
  };

  const needsAttention = accounts.filter((a) => a.status === 'EXPIRED' || a.issue).length;
  const connectedPlatforms = new Set(accounts.filter((a) => a.status !== 'DISCONNECTED').map((a) => a.platform));

  return (
    <div className="space-y-6">
      <PageHeader
        breadcrumb="Configuration"
        title="Connected Social Channels"
        subtitle="Connect the profiles Postwave can publish to, and see which ones need your attention."
        actions={
          <Button variant="primary" size="md" onClick={() => openConnect()} icon={<Plus className="w-3.5 h-3.5" />}>
            Connect Account
          </Button>
        }
      />

      {needsAttention > 0 && (
        <div className="p-3.5 rounded-lg bg-amber-50 border border-amber-200 flex items-start gap-3">
          <AlertCircle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
          <div className="text-xs text-amber-900">
            <strong>{needsAttention} account{needsAttention > 1 ? 's need' : ' needs'} attention.</strong> Reconnect
            {needsAttention > 1 ? ' them' : ' it'} so scheduled posts can be published.
          </div>
        </div>
      )}

      {/* Connected Accounts Section */}
      <div className="space-y-3">
        <h2 className="text-xs font-bold text-slate-900 uppercase tracking-wider">
          Active Accounts ({accounts.length}){loading ? ' · loading' : ''}
        </h2>

        {accounts.length > 0 ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {accounts.map((acc) => {
              const isExpired = acc.status === 'EXPIRED';
              const name = acc.accountName || platformName(acc.platform);

              return (
                <div
                  key={acc.id}
                  className={`bg-white rounded-xl border p-4 space-y-3 shadow-subtle transition-all ${
                    isExpired ? 'border-amber-300 ring-1 ring-amber-500/20' : 'border-slate-200 hover:border-slate-300'
                  }`}
                >
                  <div className="flex items-start justify-between">
                    <div className="flex items-center gap-3 min-w-0">
                      <div
                        aria-hidden="true"
                        className="w-10 h-10 rounded-lg bg-slate-100 border border-slate-200 flex items-center justify-center text-xs font-bold text-slate-600 shrink-0"
                      >
                        {name.charAt(0).toUpperCase()}
                      </div>
                      <div className="min-w-0">
                        <h3 className="text-xs font-bold text-slate-900 truncate">{name}</h3>
                        <div className="text-[11px] text-slate-500 font-medium">
                          {platformName(acc.platform)}
                          {acc.accountHandle ? ` · @${acc.accountHandle}` : ''}
                          {describeAccountType(acc.accountType) ? ` · ${describeAccountType(acc.accountType)}` : ''}
                        </div>
                      </div>
                    </div>

                    <div>
                      {isExpired ? (
                        <Badge variant="amber" icon={<AlertCircle className="w-3 h-3" />}>
                          Reconnect needed
                        </Badge>
                      ) : (
                        <Badge variant="emerald" icon={<CheckCircle2 className="w-3 h-3" />}>
                          Connected
                        </Badge>
                      )}
                    </div>
                  </div>

                  {acc.issue && (
                    <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-2.5 leading-relaxed">
                      {acc.issue}
                    </p>
                  )}

                  <div className="flex items-center justify-between pt-1 border-t border-slate-100">
                    <button
                      onClick={() => handleDisconnect(acc.id, name)}
                      className="text-xs text-slate-400 hover:text-rose-600 font-semibold transition-colors"
                    >
                      Disconnect
                    </button>
                    {isExpired && (
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() => handleConnect(acc.platform)}
                        icon={<RefreshCw className="w-3 h-3" />}
                      >
                        Reconnect
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <EmptyState
            icon={<Users2 className="w-6 h-6" />}
            title="No social accounts connected yet"
            description="Connect a platform below. You approve access on the platform itself; Postwave never sees your password."
            actionLabel="Connect Social Channel"
            onAction={() => openConnect()}
          />
        )}
      </div>

      {/* Platform directory: real availability from the server */}
      <div className="space-y-3 pt-4 border-t border-slate-200">
        <h2 className="text-xs font-bold text-slate-900 uppercase tracking-wider">Platforms</h2>

        {connectable !== null && !canConnect('INSTAGRAM') && (
          <p className="text-[11px] text-slate-500 leading-relaxed">
            Instagram connection is unavailable because the server is not set up for Instagram yet.
          </p>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {PLATFORM_DIRECTORY.map((plat) => {
            const isConnected = connectedPlatforms.has(plat.id);
            const available = canConnect(plat.id);
            const Icon = plat.icon;

            return (
              <div
                key={plat.id}
                className="p-3.5 rounded-xl bg-white border border-slate-200 shadow-subtle flex items-center justify-between gap-2"
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <div className={`w-7 h-7 rounded-lg border flex items-center justify-center shrink-0 ${plat.bg}`}>
                    <Icon className={`w-3.5 h-3.5 ${plat.color}`} />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-xs font-bold text-slate-900 truncate">{plat.name}</h3>
                  </div>
                </div>

                {isConnected ? (
                  <Badge variant="emerald">Connected</Badge>
                ) : available ? (
                  <Button variant="outline" size="sm" onClick={() => openConnect(plat.id)}>
                    Connect
                  </Button>
                ) : (
                  <Button variant="outline" size="sm" disabled title="This platform is not configured on the server yet">
                    Not configured
                  </Button>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <Modal isOpen={showConnectModal} onClose={() => setShowConnectModal(false)} title="Connect Social Channel">
        <div className="space-y-3.5">
          {connectableOptions.length > 0 ? (
            <>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700 block">Platform</label>
                <select
                  value={connectPlatform}
                  onChange={(e) => setConnectPlatform(e.target.value)}
                  className="w-full h-9 px-2.5 bg-white border border-slate-200 rounded-lg text-xs text-slate-800 font-semibold focus:outline-none focus:border-indigo-600"
                >
                  {connectableOptions.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              <p className="text-[11px] text-slate-500 leading-relaxed">
                You will sign in with the platform and approve access there. Postwave never asks for your password.
                The account appears here only after the platform confirms the connection.
              </p>

              <Button
                variant="primary"
                size="md"
                type="button"
                loading={submitting}
                onClick={() => handleConnect(connectPlatform)}
                className="w-full"
              >
                Continue to platform
              </Button>
            </>
          ) : (
            <p className="text-xs text-slate-600 leading-relaxed">
              No platforms are available to connect yet. Check back soon.
            </p>
          )}
        </div>
      </Modal>
    </div>
  );
};
