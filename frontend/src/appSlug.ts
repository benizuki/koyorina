export function validAppSlug(value: string) {
  return !!value && value.length <= 32 && /^[a-zA-Z0-9]+(-[a-zA-Z0-9]+)*$/.test(value)
}
