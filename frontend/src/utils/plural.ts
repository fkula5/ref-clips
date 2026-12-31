export const dayOption = (value: number) => ({ value, label: `${value} ${value === 1 ? 'dzień' : 'dni'}` })

export function clipCount(n: number) {
  const few = n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14)
  return `${n} ${n === 1 ? 'klip' : few ? 'klipy' : 'klipów'}`
}
