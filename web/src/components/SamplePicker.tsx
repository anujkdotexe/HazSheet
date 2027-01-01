import { useState } from "react";
import type { SampleFile } from "../api/types";
import { Button } from "./Button";

/** The made-up files a visitor can run without one of their own. */
export function SamplePicker({ samples, onPick }: { samples: SampleFile[]; onPick: (file: File) => void }) {
  const [failed, setFailed] = useState(false);

  async function use(sample: SampleFile) {
    setFailed(false);
    try {
      const response = await fetch(`/sample/${sample.file_name}`);
      if (!response.ok) {
        throw new Error(String(response.status));
      }
      onPick(new File([await response.blob()], sample.file_name, { type: "application/pdf" }));
    } catch {
      setFailed(true);
    }
  }

  return (
    <section className="sample-picker" aria-labelledby="sample-heading">
      <h2 id="sample-heading">Try a made-up sample</h2>
      <p className="muted-note">
        Sample runs replay recorded replies at a steady pace. No model reads the file, and they do not use your daily
        runs.
      </p>
      <ul className="sample-list">
        {samples.map((sample) => (
          <li key={sample.id} className="sample-card">
            <h3>{sample.title}</h3>
            <p>{sample.description}</p>
            <div className="sample-actions">
              <Button type="button" variant="secondary" onClick={() => void use(sample)}>
                {`Use ${sample.title.toLowerCase()}`}
              </Button>
              <a href={`/sample/${sample.file_name}`} download>
                Download
              </a>
            </div>
          </li>
        ))}
      </ul>
      {failed ? <p role="alert">That sample could not be loaded. Try again.</p> : null}
    </section>
  );
}
