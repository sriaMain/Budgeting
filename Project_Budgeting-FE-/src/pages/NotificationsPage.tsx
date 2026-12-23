import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bell, CheckCheck, Loader2 } from 'lucide-react';
import toast from 'react-hot-toast';
import { AppShell } from '../components/AppShell';
import { Tabs, type TabItem } from '../components/Tabs';
import axiosInstance from '../utils/axiosInstance';
import { formatDateTime } from '../utils/date';

export interface NotificationEntry {
  id: number;
  category: string;
  module: string;
  action: string;
  object_id: string;
  actor_name: string;
  title: string;
  message: string;
  link: string;
  is_read: boolean;
  created_at: string;
}

interface NotificationPage {
  results: NotificationEntry[];
  total: number;
  unread_count: number;
}

/** Tells the header bell to refresh its badge after a change made on this page. */
export const NOTIFICATIONS_CHANGED_EVENT = 'notifications:changed';
const announceChange = () => window.dispatchEvent(new Event(NOTIFICATIONS_CHANGED_EVENT));

const PAGE_SIZE = 25;

const MODULE_TABS: TabItem[] = [
  { key: '', label: 'All' },
  { key: 'vendor', label: 'Vendors' },
  { key: 'project', label: 'Projects' },
  { key: 'quotation', label: 'Quotations' },
  { key: 'client', label: 'Clients' },
  { key: 'freelancer', label: 'Freelancers' },
  { key: 'task', label: 'Tasks' },
];

const MODULE_LABEL: Record<string, string> = {
  vendor: 'Vendor', vendor_approval: 'Vendor', project: 'Project', quotation: 'Quotation', client: 'Client',
  freelancer: 'Freelancer', task: 'Task', finance: 'Finance', general: 'General',
};

/** Every notification for the signed-in user, newest first, with module filter and paging. */
const NotificationsPage: React.FC = () => {
  const navigate = useNavigate();
  const [module, setModule] = useState('');
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [items, setItems] = useState<NotificationEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchPage = async (offset: number, filters = { module, unreadOnly }) => {
    const res = await axiosInstance.get<NotificationPage>('/notifications/', {
      params: {
        limit: PAGE_SIZE, offset, module: filters.module || undefined,
        unread_only: filters.unreadOnly ? 'true' : undefined,
      },
    });
    return res.data;
  };

  // Ignores a slower response for filters the user has already moved away from.
  const requestId = useRef(0);
  const loadFirstPage = useCallback((filters: { module: string; unreadOnly: boolean }) => {
    const id = ++requestId.current;
    axiosInstance
      .get<NotificationPage>('/notifications/', {
        params: { limit: PAGE_SIZE, offset: 0, module: filters.module || undefined, unread_only: filters.unreadOnly ? 'true' : undefined },
      })
      .then((res) => {
        if (id !== requestId.current) return;
        setItems(res.data.results);
        setTotal(res.data.total);
        setUnreadCount(res.data.unread_count);
        setError(null);
      })
      .catch(() => { if (id === requestId.current) setError('Could not load notifications.'); })
      .finally(() => { if (id === requestId.current) setLoading(false); });
  }, []);

  useEffect(() => {
    loadFirstPage({ module: '', unreadOnly: false });
  }, [loadFirstPage]);

  const applyFilters = (next: { module: string; unreadOnly: boolean }) => {
    setModule(next.module);
    setUnreadOnly(next.unreadOnly);
    setLoading(true);
    loadFirstPage(next);
  };

  const loadMore = async () => {
    setLoadingMore(true);
    try {
      const data = await fetchPage(items.length);
      setItems((prev) => [...prev, ...data.results.filter((n) => !prev.some((p) => p.id === n.id))]);
      setTotal(data.total);
      setUnreadCount(data.unread_count);
    } catch {
      toast.error('Could not load more notifications.');
    } finally {
      setLoadingMore(false);
    }
  };

  const markRead = async (n: NotificationEntry) => {
    if (n.is_read) return;
    setItems((prev) => prev.map((p) => (p.id === n.id ? { ...p, is_read: true } : p)));
    setUnreadCount((c) => Math.max(0, c - 1));
    try {
      await axiosInstance.post(`/notifications/${n.id}/read/`);
      announceChange();
    } catch {
      setItems((prev) => prev.map((p) => (p.id === n.id ? { ...p, is_read: false } : p)));
      setUnreadCount((c) => c + 1);
    }
  };

  const markAllRead = async () => {
    try {
      await axiosInstance.post('/notifications/mark-all-read/');
      setItems((prev) => prev.map((p) => ({ ...p, is_read: true })));
      setUnreadCount(0);
      announceChange();
    } catch {
      toast.error('Could not mark notifications as read.');
    }
  };

  const open = (n: NotificationEntry) => {
    void markRead(n);
    if (n.link) navigate(n.link);
  };

  return (
    <AppShell
      breadcrumb="Inbox"
      title="Notifications"
      actions={unreadCount > 0 && (
        <button
          type="button"
          onClick={markAllRead}
          className="inline-flex items-center gap-1.5 rounded-lg border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
        >
          <CheckCheck className="h-4 w-4" /> Mark all read
        </button>
      )}
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Tabs tabs={MODULE_TABS} active={module} onChange={(key) => applyFilters({ module: key, unreadOnly })} />
          <label className="flex items-center gap-2 text-sm text-gray-600 dark:text-gray-300">
            <input type="checkbox" checked={unreadOnly} onChange={(e) => applyFilters({ module, unreadOnly: e.target.checked })} className="rounded" />
            Unread only{unreadCount > 0 ? ` (${unreadCount})` : ''}
          </label>
        </div>

        <div className="rounded-lg border border-gray-200 bg-white shadow-sm dark:border-gray-800 dark:bg-gray-900">
          {loading ? (
            <p className="flex items-center justify-center gap-2 p-10 text-sm text-gray-500 dark:text-gray-400">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading…
            </p>
          ) : error ? (
            <p className="p-10 text-center text-sm text-red-600 dark:text-red-400">{error}</p>
          ) : items.length === 0 ? (
            <div className="p-12 text-center">
              <Bell className="mx-auto mb-3 h-8 w-8 text-gray-300 dark:text-gray-600" />
              <p className="text-sm text-gray-500 dark:text-gray-400">
                {unreadOnly ? 'No unread notifications.' : 'No notifications yet.'}
              </p>
            </div>
          ) : (
            <ul className="divide-y divide-gray-100 dark:divide-gray-800">
              {items.map((n) => (
                <li key={n.id} className={n.is_read ? '' : 'bg-teal-50/40 dark:bg-violet-500/5'}>
                  <div className="flex items-start gap-3 px-4 py-3">
                    <span
                      className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${n.is_read ? 'bg-transparent' : 'bg-teal-600'}`}
                      aria-label={n.is_read ? undefined : 'Unread'}
                    />
                    <button type="button" onClick={() => open(n)} className="min-w-0 flex-1 text-left" disabled={!n.link && n.is_read}>
                      <span className={`block text-sm ${n.is_read ? 'text-gray-700 dark:text-gray-300' : 'font-semibold text-gray-900 dark:text-white'}`}>
                        {n.title}
                      </span>
                      {n.message && <span className="mt-0.5 block text-sm text-gray-500 dark:text-gray-400">{n.message}</span>}
                      <span className="mt-1 block text-xs text-gray-400 dark:text-gray-500">
                        {MODULE_LABEL[n.module] ?? n.module} · {formatDateTime(n.created_at)}
                        {n.actor_name ? ` · by ${n.actor_name}` : ''}
                      </span>
                    </button>
                    {!n.is_read && (
                      <button
                        type="button"
                        onClick={() => markRead(n)}
                        className="shrink-0 text-xs font-medium text-teal-700 hover:underline dark:text-teal-400"
                      >
                        Mark read
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        {!loading && items.length < total && (
          <div className="text-center">
            <button
              type="button"
              onClick={loadMore}
              disabled={loadingMore}
              className="inline-flex items-center gap-2 rounded-lg border border-gray-300 px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
            >
              {loadingMore && <Loader2 className="h-4 w-4 animate-spin" />} Load more ({total - items.length} older)
            </button>
          </div>
        )}
      </div>
    </AppShell>
  );
};

export default NotificationsPage;
