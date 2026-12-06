import { Dialog } from 'quasar'

interface ConfirmOptions {
  title: string
  message: string
  ok: string
  cancel?: string
}

export function confirmDialog({ title, message, ok, cancel = 'Anuluj' }: ConfirmOptions): Promise<boolean> {
  return new Promise(resolve => {
    Dialog.create({
      title,
      message,
      persistent: true,
      cancel: { label: cancel, flat: true },
      ok: { label: ok, color: 'primary' },
    }).onOk(() => resolve(true)).onCancel(() => resolve(false)).onDismiss(() => resolve(false))
  })
}
