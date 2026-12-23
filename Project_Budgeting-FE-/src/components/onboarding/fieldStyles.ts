/**
 * Shared look for the onboarding form controls (Client, Vendor and Freelancer onboarding, the KYC
 * drawers and every field inside <CompactFields>). One height for every single-line control:
 * text inputs, dropdown triggers, the country / phone pickers (text-sm, py-2, 1px border = 40px).
 */
export const LABEL_CLASS = 'block text-[13px] font-medium text-gray-700 mb-1.5 dark:text-gray-300';

export const INPUT_CLASS =
  'w-full rounded-lg border border-gray-300 bg-gray-50/60 px-3 py-2 text-sm leading-6 text-gray-900 shadow-xs ' +
  'placeholder:text-gray-400 hover:border-gray-400 hover:bg-white ' +
  'focus:outline-none focus:border-blue-600 focus:bg-white focus:ring-3 focus:ring-blue-600/15 ' +
  'disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500 disabled:hover:border-gray-300 ' +
  'dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 dark:placeholder:text-gray-500 dark:hover:border-gray-600 dark:hover:bg-gray-800 ' +
  'dark:focus:border-violet-500 dark:focus:ring-violet-500/20 dark:disabled:bg-gray-800/60 dark:disabled:text-gray-500 ' +
  'transition-colors';

/** Added after INPUT_CLASS; `!` so it wins over the neutral border / focus colours. */
export const INPUT_ERROR_CLASS =
  'border-red-500! bg-red-50/40! focus:border-red-500! focus:ring-red-500/15! dark:border-red-500! dark:bg-red-950/30!';

/**
 * Roomier variant for short forms inside a modal (Invite Freelancer / Invite Vendor), applied by
 * <ModalFormFields>. 48px single-line controls, white background, 1px border, violet focus ring
 * (the app's brand accent). Errors reuse INPUT_ERROR_CLASS / ERROR_TEXT_CLASS.
 */
export const MODAL_LABEL_CLASS = 'block text-sm font-medium text-gray-700 mb-2 dark:text-gray-300';

const MODAL_CONTROL_BASE =
  'w-full rounded-lg border border-gray-300 bg-white px-4 text-sm text-gray-900 shadow-xs ' +
  'placeholder:text-gray-500 hover:border-gray-400 ' +
  'focus:outline-none focus:border-violet-600 focus:ring-3 focus:ring-violet-600/15 ' +
  'disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500 disabled:hover:border-gray-300 ' +
  'dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 dark:placeholder:text-gray-400 dark:hover:border-gray-600 ' +
  'dark:focus:border-violet-500 dark:focus:ring-violet-500/20 dark:disabled:bg-gray-800/60 ' +
  'transition-colors';

export const MODAL_INPUT_CLASS = `${MODAL_CONTROL_BASE} h-12`;

/** Same look as MODAL_INPUT_CLASS; ~5 lines tall, user can grow it vertically only. */
export const MODAL_TEXTAREA_CLASS = `${MODAL_CONTROL_BASE} block min-h-28 py-3 leading-6 resize-y`;

export const ERROR_TEXT_CLASS = 'mt-1.5 text-xs font-medium text-red-600 dark:text-red-400';
export const HINT_TEXT_CLASS = 'mt-1.5 text-xs text-gray-500 dark:text-gray-400';
