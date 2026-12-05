export function isDrawerBackdropClick(event: MouseEvent) {
  const bounds = (event.currentTarget as HTMLDialogElement).getBoundingClientRect()
  return event.clientX < bounds.left || event.clientX >= bounds.right
    || event.clientY < bounds.top || event.clientY >= bounds.bottom
}
