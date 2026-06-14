import Icon from '@/app/component/Icon';
import { getUsers } from '@/lib/api';
import { ROLE_PERMS } from '@/lib/dummy-data';
import type { User } from '@/lib/types';

const ROLE_COLOR: Record<string, string> = {
  'Administrator':  'pill-purple',
  'Analyst':        'pill-blue',
  'Branch Officer': 'pill-green',
  'Viewer':         'pill',
};

const STATUS_MAP: Record<string, [string, string]> = {
  active:    ['pill-green', 'Active'],
  invited:   ['pill-blue',  'Invited'],
  suspended: ['pill-red',   'Suspended'],
};

function StatusPill({ status }: { status: User['status'] }) {
  const [cls, label] = STATUS_MAP[status] ?? ['', status];
  return <span className={`pill dot ${cls}`}>{label}</span>;
}

export default async function UsersPage() {
  const users = await getUsers();

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 22 }}>
        <div>
          <div className="eyebrow">Access management</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>Users</h1>
        </div>
        <button className="btn btn-primary">
          <Icon name="plus" size={15} /> Invite user
        </button>
      </div>

      <div className="row" style={{ marginBottom: 16, gap: 10 }}>
        <div className="input" style={{ display: 'flex', alignItems: 'center', gap: 8, maxWidth: 280, padding: '8px 12px' }}>
          <Icon name="search" size={15} style={{ color: 'var(--text-faint)' }} />
          <input
            style={{ border: 'none', outline: 'none', background: 'none', flex: 1, fontFamily: 'inherit', fontSize: 13.5, color: 'var(--text)' }}
            placeholder="Search users…"
          />
        </div>
        <button className="btn btn-ghost"><Icon name="filter" size={14} /> Role</button>
      </div>

      <div className="card">
        <table className="tbl hover">
          <thead>
            <tr>
              <th>User</th>
              <th>Role</th>
              <th>Team</th>
              <th>Permissions</th>
              <th>Status</th>
              <th>Last active</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {users.map((u, i) => {
              const perms = ROLE_PERMS[u.role] ?? [];
              return (
                <tr key={i}>
                  <td>
                    <div className="user-cell">
                      <div className="avatar" style={{ background: u.tint }}>{u.initials}</div>
                      <div>
                        <b>{u.name}</b>
                        <small>{u.email}</small>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span className={`pill ${ROLE_COLOR[u.role] ?? ''}`}>{u.role}</span>
                  </td>
                  <td className="muted">{u.team}</td>
                  <td>
                    <div className="row" style={{ gap: 5, flexWrap: 'wrap', maxWidth: 220 }}>
                      {perms.slice(0, 2).map((p, j) => (
                        <span className="pill" key={j} style={{ fontSize: 10.5 }}>{p}</span>
                      ))}
                      {perms.length > 2 && (
                        <span className="pill" style={{ fontSize: 10.5 }}>+{perms.length - 2}</span>
                      )}
                    </div>
                  </td>
                  <td><StatusPill status={u.status} /></td>
                  <td className="faint" style={{ fontSize: 12.5 }}>{u.last}</td>
                  <td>
                    <button className="icon-btn"><Icon name="dots" size={16} /></button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
