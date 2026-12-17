import React, { useCallback, useEffect, useState } from 'react';
import { api } from './api.js';

const starter = {
  navigation: [
    { view: 'dashboard', label: 'Dashboard', visible: true, order: 0 },
    { view: 'purchase-requests', label: 'Purchase requests', visible: true, order: 1 },
    { view: 'purchase-orders', label: 'Purchase orders', visible: true, order: 2 }
  ],
  modules: [{
    key: 'asset_register', name: 'Asset register', description: 'Company-specific asset records',
    fields: [
      { key: 'asset_name', label: 'Asset name', type: 'text', required: true },
      { key: 'purchase_date', label: 'Purchase date', type: 'date', required: false }
    ]
  }],
  theme: { accent: '#4f46e5', logo_text: '' }
};

export default function DeveloperWorkspace() {
  const [items, setItems] = useState([]);
  const [config, setConfig] = useState(null);
  const [owner, setOwner] = useState(false);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [manifest, setManifest] = useState(JSON.stringify(starter, null, 2));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    const [requests, active] = await Promise.all([
      api.get('/developer/requests'), api.get('/developer/ui-config')
    ]);
    setItems(requests.items || []);
    setOwner(Boolean(requests.owner));
    setConfig(active);
  }, []);

  useEffect(() => { refresh().catch((e) => setError(e.message || 'Could not load developer workspace')); }, [refresh]);

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true); setError(''); setMessage('');
    try {
      const proposal = JSON.parse(manifest);
      await api.post('/developer/requests', { title, request_text: description, proposal });
      setTitle(''); setDescription('');
      setMessage('Submitted for company-owner approval. Nothing changes until approval.');
      await refresh();
    } catch (e) {
      setError(e instanceof SyntaxError ? 'The proposal must be valid JSON.' : (e.message || 'Submission failed'));
    } finally { setBusy(false); }
  };

  const decide = async (id, decision) => {
    if (!owner) return;
    setBusy(true); setError(''); setMessage('');
    try {
      if (decision === 'approve') await api.post(`/developer/requests/${id}/approve`, {});
      else await api.post(`/developer/requests/${id}/reject`, { note: 'Rejected by company owner' });
      setMessage(decision === 'approve' ? 'Approved and published for this company only.' : 'Request rejected; active interface unchanged.');
      await refresh();
    } catch (e) { setError(e.message || 'Decision failed'); }
    finally { setBusy(false); }
  };

  return (
    <section className="developer-workspace">
      <header className="screen-head">
        <div><h2>Company Developer Workspace</h2>
          <p className="muted">Company-scoped customization. Every interface change waits for the company owner.</p></div>
        <span className="badge">{owner ? 'Company owner' : 'Member access'}</span>
      </header>
      {message && <p className="text-good" role="status">{message}</p>}
      {error && <p className="text-bad" role="alert">{error}</p>}
      <div className="card">
        <h3>Propose a company-specific change</h3>
        <p className="muted">Describe the change and provide a declarative JSON manifest. The proposal stays inactive until the owner approves it.</p>
        <form onSubmit={submit} className="form-grid">
          <label>Change title<input required maxLength="180" value={title} onChange={e => setTitle(e.target.value)} /></label>
          <label>What should change?<textarea required minLength="10" maxLength="12000" rows="3" value={description} onChange={e => setDescription(e.target.value)} /></label>
          <label>UI / module proposal (JSON)<textarea required rows="16" spellCheck="false" value={manifest} onChange={e => setManifest(e.target.value)} /></label>
          <div><button className="btn btn-primary" disabled={busy || !title.trim() || description.trim().length < 10}>Submit for owner approval</button></div>
        </form>
      </div>
      <div className="card">
        <h3>Active company interface</h3>
        <p className="muted">Published version: {config?.version ?? '—'}</p>
        {(config?.config?.navigation || []).length > 0 &&
          <ul>{config.config.navigation.filter(x => x.visible).sort((a,b) => a.order-b.order).map(x =>
            <li key={x.view}>{x.label} <small className="muted">({x.view})</small></li>)}</ul>}
        {(config?.config?.modules || []).length > 0 &&
          <div><h4>Company modules</h4>{config.config.modules.map(m =>
            <article key={m.key} className="developer-module"><strong>{m.name}</strong>
              <p className="muted">{m.description}</p>
              <small>{m.fields.map(f => f.label).join(' · ')}</small></article>)}</div>}
        {!config?.version && <p className="muted">No custom interface changes have been published.</p>}
      </div>
      <div className="card">
        <h3>Change requests and owner approvals</h3>
        {!items.length ? <p className="muted">No development requests yet.</p> : items.map(item =>
          <article key={item.id} className="developer-request">
            <div className="row-between"><strong>{item.title}</strong><span className="status-pill">{item.status}</span></div>
            <p>{item.request_text}</p>
            <details><summary>Review proposed manifest</summary><pre>{JSON.stringify(item.proposal, null, 2)}</pre></details>
            {item.review_note && <p className="muted">{item.review_note}</p>}
            {owner && item.status === 'pending_owner_approval' &&
              <div className="actions">
                <button className="btn btn-primary" disabled={busy} onClick={() => decide(item.id, 'approve')}>Approve and publish</button>
                <button className="btn btn-outline" disabled={busy} onClick={() => decide(item.id, 'reject')}>Reject</button>
              </div>}
          </article>)}
      </div>
      <p className="muted">Safety: this release supports validated declarative manifests, not arbitrary executable Python, JavaScript, SQL or shell. Code execution is never performed inside the API server.</p>
    </section>
  );
}
