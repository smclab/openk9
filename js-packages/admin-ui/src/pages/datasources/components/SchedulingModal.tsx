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
import { InputBooleanSimple } from "@components/Form/Inputs/InputBooleanSimple";
import CloseIcon from "@mui/icons-material/Close";
import {
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  IconButton,
  Slide,
  Typography,
  useTheme,
} from "@mui/material";
import React from "react";
import { useTranslation } from "react-i18next";
import { DataSourcesQuery } from "../../../graphql-generated";

type DatasourceRow = NonNullable<
  NonNullable<NonNullable<NonNullable<DataSourcesQuery["datasources"]>["edges"]>[number]>["node"]
>;

export type SchedulingDatasource = Pick<
  DatasourceRow,
  "schedulable" | "scheduling" | "reindexable" | "reindexing" | "purgeable" | "purging" | "purgeMaxAge"
> & { id: string; name: string };

type SchedulingFlags = { schedulable: boolean; reindexable: boolean; purgeable: boolean };

export type SchedulingChanges = Partial<SchedulingFlags>;

type SchedulingModalProps = {
  datasource: SchedulingDatasource;
  saving: boolean;
  onSave(changes: SchedulingChanges): void;
  onClose(): void;
};

const flagKeys = ["schedulable", "reindexable", "purgeable"] as const;

export function SchedulingModal({ datasource, saving, onSave, onClose }: SchedulingModalProps) {
  const { t } = useTranslation();
  const theme = useTheme();
  const initial: SchedulingFlags = {
    schedulable: datasource.schedulable ?? false,
    reindexable: datasource.reindexable ?? false,
    purgeable: datasource.purgeable ?? false,
  };
  const [flags, setFlags] = React.useState(initial);

  const changes: SchedulingChanges = {};
  for (const key of flagKeys) {
    if (flags[key] !== initial[key]) changes[key] = flags[key];
  }
  const hasChanges = Object.keys(changes).length > 0;

  const switches: ReadonlyArray<{ key: keyof SchedulingFlags; label: string; details: string[] }> = [
    { key: "schedulable", label: t("pages.datasources.scheduling"), details: [datasource.scheduling ?? "-"] },
    { key: "reindexable", label: t("pages.datasources.reindexing"), details: [datasource.reindexing ?? "-"] },
    {
      key: "purgeable",
      label: t("pages.datasources.purging"),
      details: [
        datasource.purging ?? "-",
        `${t("pages.datasources.cron.max-purge-age")}: ${datasource.purgeMaxAge ?? "-"}`,
      ],
    },
  ];

  const titleId = React.useId();
  const descriptionId = React.useId();
  const close = saving ? undefined : onClose;

  return (
    <Dialog
      open
      onClose={close}
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      TransitionComponent={Slide}
      transitionDuration={500}
      fullWidth
      maxWidth="sm"
      sx={{
        "& .MuiDialog-paper": {
          overflow: "hidden",
          boxShadow: "0 10px 20px rgba(0,0,0,0.2)",
        },
      }}
    >
      <Box
        sx={{
          background: theme.palette.info.main,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "16px",
          borderBottom: "1px solid rgba(255, 255, 255, 0.1)",
        }}
      >
        <Typography id={titleId} variant="h6" sx={{ color: "white", fontWeight: "bold", fontSize: "1.25rem" }}>
          {t("pages.datasources.scheduling")}: {datasource.name}
        </Typography>
        <IconButton onClick={close} disabled={saving} aria-label={t("common.close")}>
          <CloseIcon sx={{ fill: "white" }} />
        </IconButton>
      </Box>
      <DialogContent sx={{ padding: "20px 16px" }}>
        <Typography id={descriptionId} variant="body1" sx={{ mb: 2 }}>
          {t("pages.datasources.scheduling-modal-description")}
        </Typography>
        {switches.map(({ key, label, details }) => (
          <Box key={key}>
            <InputBooleanSimple
              keyofF={label}
              description=""
              value={flags[key]}
              disabled={saving}
              onChange={(_event, checked) => setFlags((current) => ({ ...current, [key]: checked }))}
            />
            {details.map((detail) => (
              <Typography
                key={detail}
                variant="body2"
                color="text.secondary"
                sx={{ fontFamily: "monospace", mt: -1.5, mb: 2 }}
              >
                {detail}
              </Typography>
            ))}
          </Box>
        ))}
      </DialogContent>
      <DialogActions sx={{ display: "flex", justifyContent: "center", pb: 3 }}>
        <Button
          onClick={onClose}
          disabled={saving}
          color="primary"
          variant="outlined"
          sx={{ padding: "8px 24px", textTransform: "none", fontWeight: "bold" }}
        >
          {t("common.cancel")}
        </Button>
        <Button
          onClick={() => onSave(changes)}
          color="primary"
          variant="contained"
          disabled={!hasChanges || saving}
          sx={{
            padding: "8px 24px",
            textTransform: "none",
            fontWeight: "bold",
            boxShadow: "0 4px 8px rgba(0,0,0,0.2)",
          }}
        >
          {t("common.save")}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
