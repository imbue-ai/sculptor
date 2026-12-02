// Decimal units, so every size Sculptor quotes reads the same way: a kilobyte is a thousand bytes and a megabyte a
// million.
const UNIT_STEP = 1000;
const UNITS = ["kB", "MB", "GB", "TB"] as const;

const roundForDisplay = (value: number): number => (value >= 10 ? Math.round(value) : Math.round(value * 10) / 10);

/** A byte count as a person reads it: in the largest unit it has at least one of, to one decimal place below ten
 *  of that unit and to whole numbers from ten up. */
export const formatByteSize = (bytes: number): string => {
  if (bytes < UNIT_STEP) return `${bytes} B`;
  let size = bytes / UNIT_STEP;
  let unitIndex = 0;
  while (roundForDisplay(size) >= UNIT_STEP && unitIndex < UNITS.length - 1) {
    size /= UNIT_STEP;
    unitIndex += 1;
  }
  return `${roundForDisplay(size)} ${UNITS[unitIndex]}`;
};
