// The API composes some labels with a middle dot (shared with the classic UI); split them for display.
const SEPARATOR = ' · '

export const metaParts = (value: string) => value.split(SEPARATOR)
export const plainMeta = (value: string, glue = ', ') => metaParts(value).join(glue)
