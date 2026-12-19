import { useState } from "react";
import { recall } from "./preferences";

const sizes = [14, 15, 16, 18, 20, 22];
const spacing = [1.5, 1.6, 1.8, 2, 2.2];

export function useReading() {
  const [reading] = useState(() => ({
    size: recall("size", 15, sizes),
    line: recall("line", 1.6, spacing),
  }));
  return reading;
}
