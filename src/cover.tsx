import { callable } from "@decky/api";
import { useEffect, useState } from "react";
import { FaBookOpen } from "react-icons/fa";

const getCover = callable<[asin: string], string>("get_cover");
const known = new Map<string, string>();

export function Cover({ asin, size }: { asin: string; size: number }) {
  const [url, setUrl] = useState(known.get(asin) ?? "");
  useEffect(() => {
    let alive = true;
    setUrl(known.get(asin) ?? "");
    if (asin && !known.has(asin))
      getCover(asin)
        .then((found) => {
          if (found) known.set(asin, found);
          if (alive) setUrl(found);
        })
        .catch(() => {});
    return () => {
      alive = false;
    };
  }, [asin]);
  const box = { width: size, height: size, borderRadius: 4, flexShrink: 0 };
  return url ? (
    <img src={url} style={{ ...box, objectFit: "cover" }} onError={() => setUrl("")} />
  ) : (
    <div style={{ ...box, display: "flex", alignItems: "center", justifyContent: "center", background: "#ffffff1a" }}>
      <FaBookOpen />
    </div>
  );
}
