import React, { useEffect, useState } from 'react';
import { Badge } from '../ui/Badge';
import { api } from '../../lib/api';
import { providerStateLabel, providerStateVariant } from '../../lib/providerStatus';

interface ProviderRow {
  platform: string;
  name: string;
  state: string;
  credentials_configured: boolean;
  connectable: boolean;
  callback_url: string | null;
  required_permissions: string[];
  restrictions: string;
  declared_review_state: string | null;
  connection_test: unknown;
  last_verified_at: string | null;
}

// Owner-only. The server returns configuration status and public callback URLs. It never returns secrets.
export const ProviderSetupView: React.FC = () => {
  const [rows, setRows] = useState<ProviderRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getProviderStatus()
      .then((data: { providers: ProviderRow[] }) => setRows(data.providers))
      .catch((err: Error) => setError(err.message || 'Could not load provider status.'));
  }, []);

  if (error) {
    return <div className="text-sm text-rose-700">{error}</div>;
  }
  if (!rows) {
    return <div className="text-sm text-slate-500">Loading provider status...</div>;
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold text-slate-900">Provider Setup</h2>
        <p className="text-sm text-slate-500">
          Configuration status for each platform. A declared review state does not make a provider live.
          Connection tests and verification times are not recorded yet, so they show as not measured.
        </p>
      </div>
      {rows.map((row) => (
        <div key={row.platform} className="bg-white border border-slate-200 rounded-xl p-4 space-y-2">
          <div className="flex items-center justify-between gap-3">
            <div className="font-medium text-slate-900">{row.name}</div>
            <Badge variant={providerStateVariant(row.state)}>{providerStateLabel(row.state)}</Badge>
          </div>
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1 text-xs text-slate-600">
            <dt className="text-slate-400">Credentials</dt>
            <dd>{row.credentials_configured ? 'Configured' : 'Missing'}</dd>
            <dt className="text-slate-400">Connectable now</dt>
            <dd>{row.connectable ? 'Yes' : 'No'}</dd>
            <dt className="text-slate-400">Callback URL</dt>
            <dd className="break-all">{row.callback_url ?? 'Not applicable'}</dd>
            <dt className="text-slate-400">Permissions</dt>
            <dd>{row.required_permissions.length ? row.required_permissions.join(', ') : 'None defined'}</dd>
            <dt className="text-slate-400">Declared review state</dt>
            <dd>{row.declared_review_state ? providerStateLabel(row.declared_review_state) : 'Not declared'}</dd>
            <dt className="text-slate-400">Connection test</dt>
            <dd>Not measured</dd>
            <dt className="text-slate-400">Last verified</dt>
            <dd>Never measured</dd>
          </dl>
          <p className="text-xs text-slate-500">{row.restrictions}</p>
        </div>
      ))}
    </div>
  );
};
