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


function CustomModulePanel({ module }) {
  const [rows, setRows] = useState([]);
  const [values, setValues] = useState({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(() => api.get(`/developer/modules/${module.key}/records`)
    .then(result => setRows(result.items || [])), [module.key]);
  useEffect(() => { refresh().catch(e => setError(e.message || 'Could not load records')); }, [refresh]);
  const save = async (event) => {
    event.preventDefault(); setBusy(true); setError('');
    try {
      await api.post(`/developer/modules/${module.key}/records`, { data: values });
      setValues({}); await refresh();
    } catch (e) { setError(e.message || 'Could not save record'); }
    finally { setBusy(false); }
  };
  const remove = async (id) => {
    setBusy(true); setError('');
    try { await api.del(`/developer/modules/${module.key}/records/${id}`); await refresh(); }
    catch (e) { setError(e.message || 'Could not delete record'); }
    finally { setBusy(false); }
  };
  return <article className="developer-module">
    <h4>{module.name}</h4><p className="muted">{module.description}</p>
    <form onSubmit={save} className="form-grid">
      {module.fields.map(field => <label key={field.key}>{field.label}{field.type === 'select'
        ? <select required={field.required} value={values[field.key] ?? ''} onChange={e => setValues(v => ({...v,[field.key]:e.target.value}))}>
            <option value="">Select…</option>{(field.options || []).map(option => <option key={option}>{option}</option>)}
          </select>
        : field.type === 'boolean'
          ? <input type="checkbox" checked={Boolean(values[field.key])} onChange={e => setValues(v => ({...v,[field.key]:e.target.checked}))} />
          : <input required={field.required} type={field.type === 'number' ? 'number' : field.type === 'date' ? 'date' : 'text'}
              value={values[field.key] ?? ''} onChange={e => setValues(v => ({...v,[field.key]:field.type === 'number' ? Number(e.target.value) : e.target.value}))} />}</label>)}
      <button className="btn btn-primary" disabled={busy}>Save record</button>
    </form>
    {error && <p className="text-bad">{error}</p>}
    <h5>Records ({rows.length})</h5>
    {rows.map(row => <div className="row-between" key={row.id}>
      <span>{module.fields.map(f => `${f.label}: ${String(row.data[f.key] ?? '')}`).join(' · ')}</span>
      <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => remove(row.id)}>Delete</button>
    </div>)}
  </article>;
}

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
      setMessage('Submitted for analysis. Nothing changes until owner approval, sandbox tests and publication.');
      await refresh();
    } catch (e) {
      setError(e instanceof SyntaxError ? 'The proposal must be valid JSON.' : (e.message || 'Submission failed'));
    } finally { setBusy(false); }
  };

  const act = async (id, action) => {
    setBusy(true); setError(''); setMessage('');
    const endpoints = { analyze: 'analyze', approve: 'approve', build: 'build-sandbox', test: 'test-sandbox', publish: 'publish-sandbox', reject: 'reject' };
    try {
      const result = await api.post('/developer/requests/' + id + '/' + endpoints[action], action === 'reject' ? { note: 'Rejected by company owner' } : {});
      setMessage(action === 'publish' ? 'Sandbox tests passed; changes published for this company only.' : action === 'reject' ? 'Request rejected; active interface unchanged.' : action === 'approve' ? 'Owner approved the request for sandbox only; production remains unchanged.' : action === 'test' ? (result.test_report?.passed ? 'Sandbox tests passed.' : 'Sandbox tests failed; publication is blocked.') : action === 'build' ? 'Isolated company sandbox created.' : 'Development analysis completed.');
      await refresh();
    } catch (e) { setError(e.message || 'Development action failed'); }
    finally { setBusy(false); }
  };

  return (
    <section className="developer-workspace">
      <header className="screen-head">
        <div><h2>Company Developer Workspace</h2>
          <p className="muted">Company-scoped customization. Every change is analyzed, owner-approved, sandbox-built, tested, then published by the company owner.</p></div>
        <span className="badge">{owner ? 'Company owner' : 'Member access'}</span>
      </header>
      {message && <p className="text-good" role="status">{message}</p>}
      {error && <p className="text-bad" role="alert">{error}</p>}
      <div className="card">
        <h3>Propose a company-specific change</h3>
        <p className="muted">Describe the change and provide a declarative JSON manifest. The proposal stays inactive until the owner approves it, sandbox checks pass, and the owner publishes it.</p>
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
          <div><h4>Published company modules</h4>{config.config.modules.map(m =>
            <CustomModulePanel key={m.key} module={m} />)}</div>}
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
            {item.analysis && <details><summary>Development analysis</summary><pre>{JSON.stringify(item.analysis, null, 2)}</pre></details>}
            {item.test_report && <details><summary>Sandbox test report</summary><pre>{JSON.stringify(item.test_report, null, 2)}</pre></details>}
            <div className="actions">
              {item.status === 'submitted' && <button className="btn btn-outline" disabled={busy} onClick={() => act(item.id, 'analyze')}>Analyze</button>}
              {owner && item.status === 'analyzed' && <button className="btn btn-primary" disabled={busy} onClick={() => act(item.id, 'approve')}>Approve for sandbox</button>}
              {owner && item.status === 'approved_for_sandbox' && <button className="btn btn-primary" disabled={busy} onClick={() => act(item.id, 'build')}>Build sandbox</button>}
              {owner && item.status === 'sandbox_ready' && <button className="btn btn-primary" disabled={busy} onClick={() => act(item.id, 'test')}>Test sandbox</button>}
              {owner && item.status === 'sandbox_tested' && <button className="btn btn-primary" disabled={busy} onClick={() => act(item.id, 'publish')}>Publish tested changes</button>}
              {owner && ['submitted', 'analyzed'].includes(item.status) && <button className="btn btn-outline" disabled={busy} onClick={() => act(item.id, 'reject')}>Reject</button>}
            </div>
          </article>)}
      </div>
      <p className="muted">Safety: this release supports validated declarative manifests, not arbitrary executable Python, JavaScript, SQL or shell. Code execution is never performed inside the API server.</p>
    </section>
  );
}
