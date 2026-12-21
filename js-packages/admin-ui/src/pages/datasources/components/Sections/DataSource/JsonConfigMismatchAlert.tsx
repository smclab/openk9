/*
 * Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */
import { Alert, AlertTitle, Box, Button, Collapse, Typography } from "@mui/material";
import React from "react";
import { useTranslation } from "react-i18next";
import { JsonConfigMismatch } from "./jsonConfigMismatches";

const MAX_VALUE_LENGTH = 80;
const PREFIX = "pages.datasources.configure.json-config-mismatch";

function formatValue(value: unknown): string {
  const text = JSON.stringify(value) ?? String(value);
  return text.length > MAX_VALUE_LENGTH ? `${text.slice(0, MAX_VALUE_LENGTH)}…` : text;
}

function MismatchRow({ mismatch }: { mismatch: JsonConfigMismatch }) {
  const { t } = useTranslation();
  const description = (() => {
    switch (mismatch.kind) {
      case "invalidJson":
        return t(`${PREFIX}.invalid-json`);
      case "unknownKey":
        return t(`${PREFIX}.unknown-key`, { value: formatValue(mismatch.value) });
      case "invalidOption":
        return t(`${PREFIX}.invalid-option`, {
          value: formatValue(mismatch.value),
          options: mismatch.options.map(formatValue).join(", "),
        });
      case "droppedOptions":
        return t(`${PREFIX}.dropped-options`, {
          value: formatValue(mismatch.value),
          options: mismatch.options.map(formatValue).join(", "),
        });
      case "wrongType":
        return t(`${PREFIX}.wrong-type`, {
          value: formatValue(mismatch.value),
          found: t(`${PREFIX}.type.${mismatch.found}`),
          expected: t(`${PREFIX}.type.${mismatch.expected}`),
        });
      case "unsupportedField": {
        const cause =
          mismatch.reason === "label"
            ? t(`${PREFIX}.unsupported-label`)
            : t(`${PREFIX}.unsupported-field`, { type: mismatch.type });
        return mismatch.value === undefined
          ? cause
          : `${cause} ${t(`${PREFIX}.unsupported-value`, { value: formatValue(mismatch.value) })}`;
      }
      case "missingField":
        return t(`${PREFIX}.missing-field`, { value: formatValue(mismatch.defaultValue) });
    }
  })();

  return (
    <Typography component="li" variant="body2" sx={{ overflowWrap: "anywhere" }}>
      {mismatch.kind !== "invalidJson" && (
        <>
          <code>{mismatch.key}</code>:{" "}
        </>
      )}
      {description}
    </Typography>
  );
}

/** Connector fields the saved jsonConfig has no value for: nothing saved is changed or lost. */
function isNotice(mismatch: JsonConfigMismatch): boolean {
  return mismatch.kind === "missingField" || (mismatch.kind === "unsupportedField" && mismatch.value === undefined);
}

/** Saved values the form cannot show or keep: saving what the form holds drops them. */
function losesData(mismatch: JsonConfigMismatch): boolean {
  return (
    mismatch.kind === "invalidJson" ||
    mismatch.kind === "unknownKey" ||
    (mismatch.kind === "unsupportedField" && mismatch.value !== undefined)
  );
}

/** Lists, collapsed, what the connector form changes on its own in the saved jsonConfig. */
export function JsonConfigMismatchAlert({
  mismatches,
  readOnly,
}: {
  mismatches: JsonConfigMismatch[];
  readOnly: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = React.useState(false);
  const detailsId = React.useId();

  if (mismatches.length === 0) return null;

  const missing = mismatches.filter(isNotice);
  const differences = mismatches.filter((mismatch) => !isNotice(mismatch));
  const hasDifferences = differences.length > 0;
  // the string map input rewrites such a value as soon as it mounts, so the form already counts as edited
  const rewritesOnOpen = mismatches.some(
    (mismatch) => mismatch.kind === "wrongType" && mismatch.expected === "textMap" && mismatch.found === "object",
  );
  const severity = rewritesOnOpen || mismatches.some(losesData) ? "error" : hasDifferences ? "warning" : "info";

  return (
    <Alert
      // it stays on the page with the form: announced politely, not as an interruption
      role="status"
      severity={severity}
      sx={{ border: 1, borderColor: `${severity}.main` }}
      action={
        <Button
          color="inherit"
          size="small"
          aria-expanded={open}
          aria-controls={detailsId}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? t(`${PREFIX}.hide-details`) : t(`${PREFIX}.show-details`)}
        </Button>
      }
    >
      <AlertTitle sx={{ fontWeight: 600 }}>
        {hasDifferences ? t(`${PREFIX}.title-warning`) : t(`${PREFIX}.title-info`)}
      </AlertTitle>
      <Typography variant="body2">
        {hasDifferences
          ? t(`${PREFIX}.summary-warning`, { total: differences.length })
          : t(`${PREFIX}.summary-info`, { total: missing.length })}
      </Typography>
      <Collapse in={open} id={detailsId}>
        <Box sx={{ marginTop: "8px" }}>
          {hasDifferences && (
            <Box component="ul" sx={{ margin: 0, paddingLeft: "20px" }}>
              {differences.map((mismatch, index) => (
                <MismatchRow key={index} mismatch={mismatch} />
              ))}
            </Box>
          )}
          {missing.length > 0 && (
            <>
              {hasDifferences && (
                <Typography variant="subtitle2" sx={{ marginTop: "12px" }}>
                  {t(`${PREFIX}.missing-title`)}
                </Typography>
              )}
              <Box component="ul" sx={{ margin: 0, paddingLeft: "20px" }}>
                {missing.map((mismatch, index) => (
                  <MismatchRow key={index} mismatch={mismatch} />
                ))}
              </Box>
            </>
          )}
          {hasDifferences && !readOnly && (
            <Typography variant="body2" sx={{ marginTop: "12px" }}>
              {rewritesOnOpen ? t(`${PREFIX}.save-note-rewritten`) : t(`${PREFIX}.save-note`)}
            </Typography>
          )}
        </Box>
      </Collapse>
    </Alert>
  );
}
