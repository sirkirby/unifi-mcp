/** The same as `PAGE_LIMIT` in wrangler.toml. */
export const PER_MINUTE = 120;
/** Time enough for `withinOneMinute` to check twice on a slow machine. */
export const CHECKED_TWICE = 60_000;

/**
 * The limiter starts again with each minute of the clock. A check that such a moment fell into is made once more, with
 * another *round* to take fresh addresses from.
 */
export async function withinOneMinute(check: (round: number) => Promise<void>): Promise<void> {
  const minute = () => Math.floor(Date.now() / 60_000);
  const started = minute();
  try {
    await check(1);
  } catch (error) {
    if (minute() === started) throw error;
    await check(2);
  }
}
