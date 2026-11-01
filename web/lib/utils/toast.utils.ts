import { toast as _toast, type ToastOptions } from 'react-toastify';
import { toErrorMessage } from '@/lib/utils/error.utils';

const defaults: ToastOptions = {
  position:        'top-right',
  autoClose:       5000,
  hideProgressBar: false,
  closeOnClick:    true,
  pauseOnHover:    true,
  draggable:       false,
};

export const toast = {
  // Every error toast shows only the readable message — never a raw
  // provider dump (see error.utils.ts).
  error:   (msg: string, opts?: ToastOptions) => _toast.error(toErrorMessage(msg), { ...defaults, ...opts }),
  success: (msg: string, opts?: ToastOptions) => _toast.success(msg, { ...defaults, ...opts }),
  info:    (msg: string, opts?: ToastOptions) => _toast.info(msg,    { ...defaults, ...opts }),
  warn:    (msg: string, opts?: ToastOptions) => _toast.warn(msg,    { ...defaults, ...opts }),
};
