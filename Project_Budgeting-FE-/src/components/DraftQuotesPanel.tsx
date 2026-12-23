/**
 * Pipeline page > Drafts: quotations saved with "Save Draft". They are not part of the
 * pipeline (no stage, not in the summary cards) until submitted, which moves them to
 * Opportunity. Submitting happens only in the quotation form (Edit > Submit), where the
 * whole form is validated first; this list offers View, Edit and Delete.
 * Drafts are private to their creator; admins see everyone's.
 */
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Eye, FilePen, Pencil, Trash2 } from 'lucide-react';
import { toast } from 'react-hot-toast';
import axiosInstance from '../utils/axiosInstance';
import { parseApiErrors } from '../utils/parseApiErrors';
import { formatDate, formatDateTime } from '../utils/date';
import { formatMoney } from '../utils/format';
import { ConfirmDialog } from './ConfirmDialog';
import { EmptyState } from './EmptyState';
import { ErrorState } from './ErrorState';

export interface DraftQuote {
  quote_no: number;
  quote_name: string;
  client_id: number | null;
  client_name: string | null;
  date_of_issue: string | null;
  due_date: string | null;
  quote_value: string;
  currency: string;
  line_count: number;
  created_by: string | null;
  updated_at: string;
}

interface DraftQuotesPanelProps {
  /** Called after a draft is deleted, so the page can refresh its counts. */
  onChanged: () => void;
}

const ACTION = 'inline-flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[13px] font-medium transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 disabled:opacity-50 disabled:cursor-not-allowed';

export function DraftQuotesPanel({ onChanged }: DraftQuotesPanelProps) {
  const navigate = useNavigate();
  const [drafts, setDrafts] = useState<DraftQuote[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<DraftQuote | null>(null);

  // Bumped by Retry to fetch again.
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false; // a reply that arrives after unmount / a newer request is ignored
    axiosInstance.get<DraftQuote[]>('/quotes/drafts/')
      .then(response => {
        if (!cancelled) setDrafts(response.data);
      })
      .catch(err => {
        console.error('Failed to load drafts:', err);
        if (!cancelled) setError('Failed to load drafts. Please try again.');
      });
    return () => { cancelled = true; };
  }, [reloadKey]);

  const retry = () => {
    setError(null);
    setDrafts(null);
    setReloadKey(k => k + 1);
  };

  const confirmDelete = async () => {
    if (!toDelete) return;
    try {
      await axiosInstance.delete(`/quotes/${toDelete.quote_no}/`);
      toast.success('Draft deleted');
      setDrafts(prev => prev?.filter(d => d.quote_no !== toDelete.quote_no) ?? null);
      onChanged();
    } catch (err) {
      toast.error(parseApiErrors(err).general || 'Failed to delete the draft.');
    } finally {
      setToDelete(null);
    }
  };

  if (error) return <ErrorState message={error} onRetry={retry} />;

  if (!drafts) {
    return (
      <div role="status" aria-label="Loading drafts" className="space-y-2">
        {[0, 1, 2].map(i => <div key={i} className="h-16 animate-pulse rounded-lg bg-gray-100 dark:bg-gray-800/60" />)}
      </div>
    );
  }

  if (drafts.length === 0) {
    return (
      <div className="rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
        <EmptyState
          icon={<FilePen size={22} />}
          title="No drafts"
          description="Use Save Draft on a new quotation to keep unfinished work here, outside the pipeline."
        />
      </div>
    );
  }

  return (
    <section aria-labelledby="drafts-heading" className="rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-gray-200 px-5 py-4 dark:border-gray-800">
        <h2 id="drafts-heading" className="text-base font-semibold text-gray-900 dark:text-white">
          Drafts <span className="font-normal tabular-nums text-gray-500 dark:text-gray-400">· {drafts.length}</span>
        </h2>
        <p className="text-[13px] text-gray-500 dark:text-gray-400">Not in the pipeline or its totals until submitted. Open Edit to complete and submit a draft.</p>
      </div>
      <ul className="divide-y divide-gray-200 dark:divide-gray-800">
        {drafts.map(draft => {
          return (
            <li key={draft.quote_no} className="flex flex-col gap-3 px-5 py-4 lg:flex-row lg:items-center lg:justify-between">
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold text-gray-900 dark:text-white" title={draft.quote_name || undefined}>
                  {draft.quote_name || <span className="italic text-gray-500 dark:text-gray-400">Untitled draft</span>}
                  <span className="ml-2 font-normal text-gray-400">#{draft.quote_no}</span>
                </p>
                <p className="mt-0.5 text-[13px] text-gray-500 dark:text-gray-400">
                  {draft.client_name || 'No client yet'}
                  {' · '}{draft.line_count} {draft.line_count === 1 ? 'line' : 'lines'}
                  {' · '}<span className="tabular-nums">{formatMoney(draft.quote_value, draft.currency || 'INR', 2)}</span>
                  {draft.due_date && <>{' · '}ends {formatDate(draft.due_date)}</>}
                </p>
                <p className="mt-0.5 text-xs text-gray-400 dark:text-gray-500">
                  Last saved {formatDateTime(draft.updated_at)}{draft.created_by ? ` by ${draft.created_by}` : ''}
                </p>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <button type="button" onClick={() => navigate(`/pipeline/quote/${draft.quote_no}`)}
                  className={`${ACTION} border border-gray-300 text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800`}>
                  <Eye size={14} aria-hidden="true" /> View
                </button>
                <button type="button" onClick={() => navigate(`/pipeline/edit-quote/${draft.quote_no}`)}
                  className={`${ACTION} border border-gray-300 text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800`}>
                  <Pencil size={14} aria-hidden="true" /> Edit
                </button>
                <button type="button" onClick={() => setToDelete(draft)}
                  aria-label={`Delete draft ${draft.quote_name || draft.quote_no}`}
                  className={`${ACTION} text-risk-700 hover:bg-risk-50 dark:text-red-400 dark:hover:bg-red-500/10`}>
                  <Trash2 size={14} aria-hidden="true" /> Delete
                </button>
              </div>
            </li>
          );
        })}
      </ul>

      <ConfirmDialog
        isOpen={toDelete !== null}
        onClose={() => setToDelete(null)}
        onConfirm={confirmDelete}
        title="Delete this draft?"
        message={<>“{toDelete?.quote_name || 'Untitled draft'}” (#{toDelete?.quote_no}) and its lines will be permanently deleted. This can't be undone.</>}
        confirmLabel="Delete draft"
        cancelLabel="Keep draft"
        danger
      />
    </section>
  );
}
