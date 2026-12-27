export function formatTimestamp(value: string): string {
  return `${new Date(value).toISOString().replace("T", " ").replace(/\.\d{3}Z$/, "")} UTC`;
}

export function formatRequestTime(value: string): string {
  return `${new Date(value).toISOString().slice(11, 23)} UTC`;
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat("en-US").format(value);
}
