import { PathText } from "../../ui/PathText";
import { StatusHeading } from "../../ui/StatusMark";
import { PathInput } from "../../ui/PathInput";
import type { ReactNode } from "react";
import type {
  GuidedForm,
  PackagedLaunch,
  Preview,
  ReleaseArtifact,
  ReleaseDestination,
} from "../../api/contracts";
import { ActionList, ActionRow } from "../../ui/ActionList";
import { Button } from "../../ui/Button";
import { Section } from "../../ui/Section";
import { VirtualList } from "../../ui/VirtualList";
import { OptionCards } from "../../ui/OptionCards";
import { HelpPopover } from "../../ui/HelpPopover";
import { Notice } from "../../ui/Notice";

/** The release options both workflows' forms hold. */
type Options = Pick<
  GuidedForm["release"],
  "kind" | "name" | "names" | "directory"
>;
const pathKey = (path: string) => path;
const size = (bytes: number) =>
  bytes < 1024 * 1024
    ? `${(bytes / 1024).toFixed(1)} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

export function ReleaseContent({
  value,
  destinationError,
  destinationField,
  edit,
  disabled,
  chooseFolder,
  inspect,
  assets,
  artifact,
  build,
  open,
  outdatedNote,
  packing,
  extras,
  unapplied = [],
  apply,
  launch,
}: {
  value: Options;
  /** Why the archive cannot be saved at the chosen name and folder. */
  destinationError: string;
  /** Whether the name alone or the whole destination is at fault. */
  destinationField: ReleaseDestination["field"];
  edit: (change: Partial<Options>) => void;
  disabled: boolean;
  chooseFolder: () => void;
  inspect: ReactNode;
  /** Opens the patch's runtime asset editor, where the workflow has one. */
  assets?: () => void;
  artifact?: ReleaseArtifact;
  /** The build action's key; the archive's heading reports its outcome. */
  build: string;
  open: ReactNode;
  /** Replaces the saved archive's note on building it again. */
  outdatedNote?: ReactNode;
  packing?: ReactNode;
  /** Further rows for the archive list, such as optional player documents. */
  extras?: ReactNode;
  /** Saved outputs not in the game yet, which Apply puts there. */
  unapplied?: string[];
  apply?: ReactNode;
  /** The finished build's launch check, beside the archive it belongs to. */
  launch?: ReactNode;
}) {
  const kind = value.kind;
  return (
    <>
      <fieldset disabled={disabled}>
        <OptionCards
          label="Package type"
          value={kind}
          onChange={(key) =>
            edit({
              kind: key,
              name: value.names[key],
              names: { ...value.names, [kind]: value.name },
            })
          }
          options={[
            {
              value: "game",
              title: "Clean game ZIP",
              description: "Complete game folder, ready to extract and play.",
            },
            {
              value: "patch",
              title: "Patch ZIP",
              description: "Runtime patch for the matching original version.",
            },
          ]}
        />
        <div className="guided-package-fields">
          <label>
            Archive name
            <input
              value={value.name}
              aria-invalid={destinationError ? true : undefined}
              aria-describedby={
                destinationError ? "release-destination-error" : undefined
              }
              onChange={(event) =>
                edit({
                  name: event.target.value,
                  names: { ...value.names, [kind]: event.target.value },
                })
              }
            />
          </label>
          <label>
            Save in
            <div className="guided-folder-field">
              <PathInput
                aria-label="Save in"
                value={value.directory}
                aria-invalid={destinationField === "path" ? true : undefined}
                aria-describedby={
                  destinationField === "path"
                    ? "release-destination-error"
                    : undefined
                }
                onChange={(event) => edit({ directory: event.target.value })}
              />
              <Button onClick={chooseFolder}>Choose folder</Button>
            </div>
          </label>
          {destinationError && (
            <small
              className="field-error guided-package-error"
              id="release-destination-error"
              role="alert"
            >
              {destinationError}
            </small>
          )}
        </div>
      </fieldset>
      {!!unapplied.length && (
        <Section title="Apply saved outputs before building">
          <ActionList>
            <ActionRow
              label={
                <>
                  <strong>
                    {unapplied.length.toLocaleString()} saved{" "}
                    {unapplied.length === 1
                      ? "output is not in the game"
                      : "outputs are not in the game"}
                  </strong>
                  <small>
                    A ZIP built now would leave{" "}
                    {unapplied.length === 1 ? "it" : "them"} out.
                  </small>
                </>
              }
            >
              {apply}
            </ActionRow>
          </ActionList>
          {unapplied.length <= 8 ? (
            <ul
              className="guided-preview-paths"
              aria-label="Outputs awaiting Apply"
            >
              {unapplied.map((name) => (
                <li className="guided-preview-path" key={name}>
                  {name}
                </li>
              ))}
            </ul>
          ) : (
            <div className="guided-preview-files">
              <VirtualList
                items={unapplied}
                itemKey={pathKey}
                label="Outputs awaiting Apply"
                empty={null}
              >
                {(name) => <div className="guided-preview-path">{name}</div>}
              </VirtualList>
            </div>
          )}
        </Section>
      )}
      {packing && <Section title="Native Ace data">{packing}</Section>}
      <ActionList>
        <ActionRow
          label={
            <>
              <strong>
                Archive contents{" "}
                <HelpPopover label="Archive contents">
                  Known private and translator files are excluded. Inspect the
                  contents if you added other local material to the game.
                </HelpPopover>
              </strong>
              <small>
                {kind === "game"
                  ? "Current runtime data, plugins, assets and player documentation."
                  : "Reviewed runtime files and applied images for the matching original game."}
              </small>
            </>
          }
        >
          {inspect}
        </ActionRow>
        {kind === "patch" && assets && (
          <ActionRow
            label={
              <>
                <strong>Additional images & fonts</strong>
                <small>
                  Applied images and tracked assets are included automatically.
                  Add other player assets by exact path.
                </small>
              </>
            }
          >
            <Button disabled={disabled} onClick={assets}>
              Edit runtime assets
            </Button>
          </ActionRow>
        )}
        {extras}
      </ActionList>
      {(artifact || launch) && (
        <section
          className="guided-artifact"
          aria-label={artifact ? "Last saved archive" : "Launch check"}
        >
          <ActionList>
            {artifact && (
              <ReleaseArtifactRow
                title={`Last saved ${kind === "game" ? "game" : "patch"} ZIP`}
                artifact={artifact}
                build={build}
                open={open}
                outdatedNote={outdatedNote}
              />
            )}
            {launch}
          </ActionList>
        </section>
      )}
    </>
  );
}

/** What was seen of the finished build a patch holds. */
const packagedLaunch = ({ status, at }: PackagedLaunch) =>
  `Launch check: ${status}` + (at ? ` · ${new Date(at).toLocaleString()}` : "");

/**
 * A saved release ZIP: whether it is still on disk and matches the game, its
 * size, when it was saved and where, with `open` to show its folder. `build`
 * is the action key whose outcome its heading reports; `outdatedNote`
 * replaces the note on building it again, where the user can't yet.
 */
export function ReleaseArtifactRow({
  title,
  artifact,
  build,
  open,
  outdatedNote,
  launch = artifact.launch,
}: {
  title: string;
  artifact: ReleaseArtifact;
  /** What its build's launch check saw; null where that shows elsewhere. */
  launch?: PackagedLaunch | null;
  build?: string;
  open: ReactNode;
  outdatedNote?: ReactNode;
}) {
  return (
    <ActionRow
      label={
        <>
          <StatusHeading
            title={title}
            outcomeOf={build}
            state={
              !artifact.available
                ? "blocked"
                : artifact.current === false
                  ? "outdated"
                  : "done"
            }
          />
          <small>
            {artifact.size === null ? "Size unavailable" : size(artifact.size)}
            {artifact.saved
              ? ` · Saved ${new Date(artifact.saved).toLocaleString()}`
              : ""}
            {!artifact.available
              ? " · Missing or changed on disk"
              : artifact.current
                ? " · Matches the game"
                : ""}
          </small>
          <small>
            <PathText path={artifact.path} />
          </small>
          {launch && <small>{packagedLaunch(launch)}</small>}
          {artifact.available &&
            !artifact.current &&
            (outdatedNote === undefined ? (
              <small>
                {artifact.current === false
                  ? "Build again to include the changes."
                  : "Later game edits are included only when you build again."}
              </small>
            ) : (
              outdatedNote && <small>{outdatedNote}</small>
            ))}
        </>
      }
    >
      {open}
    </ActionRow>
  );
}

/** The parts of a release ZIP's review both workflows' reviews hold. */
export type ReleaseReviewValue = Pick<
  Preview,
  "action" | "game_version" | "overwrite" | "destination" | "paths" | "package"
>;

export function ReleaseReview({
  preview,
  inspectOnly,
  busy,
  editAssets,
  unfinished = [],
}: {
  preview: ReleaseReviewValue;
  inspectOnly: boolean;
  busy: boolean;
  /** Opens the patch's runtime asset editor, where the workflow has one. */
  editAssets?: () => void;
  /** Why the patch isn't of a finished translation, which it is built without. */
  unfinished?: readonly string[];
}) {
  const patch = preview.action === "release_patch";
  return (
    <div className="release-review">
      {patch && (
        <p>
          For the matching original game
          {preview.game_version ? `, version ${preview.game_version}` : ""}.
          Extract over that game.
        </p>
      )}
      {!!unfinished.length && (
        <Notice tone="warning">
          <div className="release-unfinished">
            <strong>Your assistant hasn&apos;t finished</strong>
            <ul>
              {unfinished.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
            <span>
              A patch built now can ship untranslated or unchecked text.
            </span>
          </div>
        </Notice>
      )}
      {preview.overwrite && (
        <div className="release-overwrite">
          <strong>
            {inspectOnly
              ? "An archive already exists here"
              : "Replace an existing ZIP"}
          </strong>
          <p className="path">
            <PathText path={preview.destination} wrap />
          </p>
          <small>
            The previous ZIP stays in place until the new archive is complete.
          </small>
        </div>
      )}
      {!preview.overwrite && (
        <p className="path">
          <PathText path={preview.destination} wrap />
        </p>
      )}
      {/* Only a patch has assets to edit; a bare count needs no panel. */}
      {patch && editAssets ? (
        <ActionList>
          <ActionRow
            label={
              <strong>
                {preview.paths.length.toLocaleString()} runtime files
              </strong>
            }
          >
            <Button disabled={busy} onClick={editAssets}>
              Edit runtime assets
            </Button>
          </ActionRow>
        </ActionList>
      ) : (
        <p>{preview.paths.length.toLocaleString()} runtime files</p>
      )}
      <div className="guided-preview-files">
        <VirtualList
          items={preview.paths}
          itemKey={pathKey}
          label="Archive runtime files"
          empty={<p>No runtime files included.</p>}
        >
          {(name) => <div className="guided-preview-path">{name}</div>}
        </VirtualList>
      </div>
      {!!preview.package?.generated?.length && (
        <details>
          <summary>Archive additions and repository metadata</summary>
          <ul className="guided-preview-paths">
            {preview.package.generated.map((name) => (
              <li className="guided-preview-path" key={name}>
                {name}
              </li>
            ))}
          </ul>
        </details>
      )}
      <details>
        <summary>
          Excluded files and folders
          {preview.package?.exclusions?.length
            ? ` (${preview.package.exclusions.length})`
            : ""}
        </summary>
        <div className="release-exclusions">
          {preview.package?.exclusions?.map((row) => (
            <p key={row.path}>
              <span className="guided-preview-path">{row.path}</span>
              <small>{row.reason}</small>
            </p>
          ))}
        </div>
        {!preview.package?.exclusions?.length && (
          <p>No selected entries were excluded.</p>
        )}
      </details>
      <p className="muted">{preview.package?.updater}</p>
      {patch && (
        <p className="muted">
          Build first saves any changes waiting in the game as checkpoints. No
          publication.
        </p>
      )}
    </div>
  );
}
