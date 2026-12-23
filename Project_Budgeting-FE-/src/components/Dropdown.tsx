/**
 * Dropdown - the app's standard single-choice picker (no external UI library).
 *
 * - Closed it shows only the selected value and a chevron; click / Enter / Space / Arrow keys open it.
 * - Long lists get a search box (automatically above SEARCH_THRESHOLD options, or `searchable`).
 * - Keyboard: Arrow Up/Down, Home/End, Enter to pick, Escape to close, Tab to leave; type-ahead on
 *   short lists without a search box.
 * - The list is rendered in a portal and placed by useAnchoredMenu: below the field, above it only
 *   when there is no room, never clipped by a drawer / card and above modal overlays.
 * - A stored value that is not among the options (legacy data) stays visible and selectable, so
 *   opening an old record never silently drops it.
 * - Loading, empty and invalid states. Inside a disabled <fieldset> the trigger is disabled too.
 */
import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, Loader2, Search, X } from 'lucide-react';
import { INPUT_CLASS, INPUT_ERROR_CLASS } from './onboarding/fieldStyles';
import { FLOATING_MENU_Z, useAnchoredMenu } from './useAnchoredMenu';

export interface DropdownOption {
  value: string;
  label: string;
  /** Secondary text, e.g. "Business" next to a vendor type. */
  description?: string;
  disabled?: boolean;
}

export interface DropdownProps {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  options: DropdownOption[];
  placeholder?: string;
  disabled?: boolean;
  invalid?: boolean;
  loading?: boolean;
  /** true / false forces the search box; default: shown when there are more than SEARCH_THRESHOLD options. */
  searchable?: boolean;
  searchPlaceholder?: string;
  emptyMessage?: string;
  /** Show an × that resets the value to ''. */
  allowClear?: boolean;
  /** Label for a stored value that isn't one of the options. Default: "<value> (not in list)". */
  unknownLabel?: (value: string) => string;
  ariaLabel?: string;
  ariaDescribedBy?: string;
  className?: string;
}

export const SEARCH_THRESHOLD = 8;
const LIST_MAX_HEIGHT = 300;

export const Dropdown: React.FC<DropdownProps> = ({
  id, value, onChange, options, placeholder = 'Select', disabled = false, invalid = false, loading = false,
  searchable, searchPlaceholder = 'Search…', emptyMessage = 'No matching options', allowClear = false,
  unknownLabel = (v) => `${v.replace(/_/g, ' ')} (not in list)`, ariaLabel, ariaDescribedBy, className = '',
}) => {
  const autoId = useId();
  const controlId = id || `dropdown-${autoId}`;
  const listId = `${controlId}-listbox`;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const typeAhead = useRef({ text: '', at: 0 });

  // Keep a legacy / unknown stored value visible instead of showing an empty field.
  const allOptions = useMemo<DropdownOption[]>(
    () => (value && !options.some((o) => o.value === value) ? [...options, { value, label: unknownLabel(value) }] : options),
    // unknownLabel is a render-time formatter; re-running on its identity is unnecessary.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [options, value],
  );
  const selected = allOptions.find((o) => o.value === value) ?? null;
  const showSearch = searchable ?? allOptions.length > SEARCH_THRESHOLD;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return allOptions;
    return allOptions
      .filter((o) => o.label.toLowerCase().includes(q) || o.description?.toLowerCase().includes(q) || o.value.toLowerCase() === q)
      .sort((a, b) => Number(b.label.toLowerCase().startsWith(q)) - Number(a.label.toLowerCase().startsWith(q)));
  }, [allOptions, query]);

  const { style } = useAnchoredMenu(triggerRef, open, { preferredHeight: LIST_MAX_HEIGHT + (showSearch ? 52 : 0), minWidth: 200 });

  const openMenu = () => {
    if (disabled || triggerRef.current?.closest('fieldset:disabled')) return;
    const index = selected ? filtered.findIndex((o) => o.value === selected.value) : -1;
    setActive(index >= 0 ? index : firstEnabled(filtered, 0, 1));
    setOpen(true);
  };
  const closeMenu = (refocus = true) => {
    setOpen(false);
    setQuery('');
    if (refocus) triggerRef.current?.focus();
  };
  const pick = (option: DropdownOption | undefined) => {
    if (!option || option.disabled) return;
    onChange(option.value);
    closeMenu();
  };

  // Focus the search box (or the list) once open, so keys go to the menu.
  useEffect(() => {
    if (!open) return;
    (showSearch ? searchRef.current : listRef.current)?.focus({ preventScroll: true });
  }, [open, showSearch]);

  // Click outside closes (the menu is portalled, so check both parts).
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      closeMenu(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  useEffect(() => {
    if (open) listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: 'nearest' });
  }, [active, open]);

  const move = (delta: 1 | -1) => setActive((i) => firstEnabled(filtered, Math.min(Math.max(i + delta, 0), filtered.length - 1), delta));

  const onMenuKeyDown = (e: React.KeyboardEvent) => {
    switch (e.key) {
      case 'ArrowDown': e.preventDefault(); move(1); break;
      case 'ArrowUp': e.preventDefault(); move(-1); break;
      case 'Home': if (!showSearch) { e.preventDefault(); setActive(firstEnabled(filtered, 0, 1)); } break;
      case 'End': if (!showSearch) { e.preventDefault(); setActive(firstEnabled(filtered, filtered.length - 1, -1)); } break;
      case 'Enter': e.preventDefault(); pick(filtered[active]); break;
      case 'Escape': e.preventDefault(); e.stopPropagation(); closeMenu(); break;
      case 'Tab': closeMenu(false); break;
      default:
        // Type-ahead on short lists (no search box): jump to the first label starting with the typed text.
        if (!showSearch && e.key.length === 1 && /\S/.test(e.key)) {
          const now = Date.now();
          const text = (now - typeAhead.current.at < 700 ? typeAhead.current.text : '') + e.key.toLowerCase();
          typeAhead.current = { text, at: now };
          const hit = filtered.findIndex((o) => !o.disabled && o.label.toLowerCase().startsWith(text));
          if (hit >= 0) setActive(hit);
        }
    }
  };

  const activeOption = filtered[active];

  const menu = open && (
    <div
      ref={menuRef}
      style={style}
      className={`${FLOATING_MENU_Z} flex flex-col overflow-hidden rounded-lg border border-gray-200 bg-white shadow-lg ring-1 ring-black/5 dark:border-gray-700 dark:bg-gray-800 dark:shadow-black/40`}
    >
      {showSearch && (
        <div className="relative shrink-0 border-b border-gray-100 p-2 dark:border-gray-700">
          <Search className="pointer-events-none absolute left-4 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" aria-hidden />
          <input
            ref={searchRef}
            type="text"
            role="combobox"
            aria-expanded
            aria-controls={listId}
            aria-activedescendant={activeOption ? `${listId}-${active}` : undefined}
            aria-label={searchPlaceholder}
            value={query}
            onChange={(e) => { setQuery(e.target.value); setActive(0); }}
            onKeyDown={onMenuKeyDown}
            placeholder={searchPlaceholder}
            autoComplete="off"
            className="w-full rounded-md border border-gray-200 bg-gray-50 py-1.5 pl-8 pr-3 text-sm text-gray-900 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/15 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100 dark:focus:border-violet-500"
          />
        </div>
      )}
      <ul
        ref={listRef}
        id={listId}
        role="listbox"
        tabIndex={-1}
        aria-labelledby={controlId}
        aria-activedescendant={!showSearch && activeOption ? `${listId}-${active}` : undefined}
        onKeyDown={showSearch ? undefined : onMenuKeyDown}
        className="min-h-0 flex-1 overflow-y-auto py-1 focus:outline-none"
      >
        {loading ? (
          <li className="flex items-center gap-2 px-3 py-2 text-sm text-gray-500 dark:text-gray-400">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading…
          </li>
        ) : filtered.length === 0 ? (
          <li className="px-3 py-2 text-sm text-gray-500 dark:text-gray-400">{query ? `${emptyMessage} for "${query.trim()}"` : 'No options available'}</li>
        ) : (
          filtered.map((option, index) => {
            const isSelected = option.value === value;
            return (
              <li
                key={option.value}
                id={`${listId}-${index}`}
                data-index={index}
                role="option"
                aria-selected={isSelected}
                aria-disabled={option.disabled || undefined}
                onMouseEnter={() => !option.disabled && setActive(index)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(option)}
                className={`mx-1 flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-2 text-sm ${
                  option.disabled
                    ? 'cursor-not-allowed text-gray-400 dark:text-gray-500'
                    : index === active
                      ? 'bg-blue-50 text-blue-900 dark:bg-violet-500/15 dark:text-white'
                      : 'text-gray-800 dark:text-gray-100'
                }`}
              >
                <span className="min-w-0 flex-1">
                  <span className={`block truncate ${isSelected ? 'font-semibold' : ''}`}>{option.label}</span>
                  {option.description && <span className="block truncate text-xs text-gray-500 dark:text-gray-400">{option.description}</span>}
                </span>
                {isSelected && <Check className="h-4 w-4 shrink-0 text-blue-600 dark:text-violet-400" aria-hidden />}
              </li>
            );
          })
        )}
      </ul>
    </div>
  );

  return (
    <>
      <button
        ref={triggerRef}
        id={controlId}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={ariaLabel}
        aria-invalid={invalid || undefined}
        aria-describedby={ariaDescribedBy}
        onClick={() => (open ? closeMenu() : openMenu())}
        onKeyDown={(e) => {
          if (!open && ['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) {
            e.preventDefault();
            openMenu();
          }
        }}
        className={`${INPUT_CLASS} ${invalid ? INPUT_ERROR_CLASS : ''} flex items-center justify-between gap-2 text-left ${open ? 'border-blue-600 bg-white ring-3 ring-blue-600/15 dark:border-violet-500' : ''} ${className}`}
      >
        {selected ? (
          <span className="flex min-w-0 items-baseline gap-2" title={selected.description ? `${selected.label} — ${selected.description}` : selected.label}>
            <span className="truncate">{selected.label}</span>
            {selected.description && <span className="truncate text-xs text-gray-500 dark:text-gray-400">{selected.description}</span>}
          </span>
        ) : (
          <span className="truncate text-gray-400 dark:text-gray-500">{loading ? 'Loading…' : placeholder}</span>
        )}
        <span className="flex shrink-0 items-center gap-1">
          {allowClear && value && !disabled && (
            <span
              role="button"
              tabIndex={-1}
              aria-label="Clear selection"
              onClick={(e) => { e.stopPropagation(); onChange(''); }}
              className="rounded p-0.5 hover:bg-gray-200 dark:hover:bg-gray-700"
            >
              <X className="h-3.5 w-3.5 text-gray-400" />
            </span>
          )}
          <ChevronDown className={`h-4 w-4 text-gray-400 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
        </span>
      </button>
      {menu && createPortal(menu, document.body)}
    </>
  );
};

/** Nearest enabled option at or after `from` (in `direction`), else `from`. */
function firstEnabled(options: DropdownOption[], from: number, direction: 1 | -1): number {
  for (let i = from; i >= 0 && i < options.length; i += direction) {
    if (!options[i].disabled) return i;
  }
  return Math.max(0, Math.min(from, options.length - 1));
}
