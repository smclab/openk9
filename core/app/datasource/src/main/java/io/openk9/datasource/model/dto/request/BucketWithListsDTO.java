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

package io.openk9.datasource.model.dto.request;

import java.util.Set;

import io.openk9.datasource.model.dto.base.BucketDTO;

import lombok.EqualsAndHashCode;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;
import lombok.experimental.SuperBuilder;
import org.eclipse.microprofile.graphql.Description;

@NoArgsConstructor
@SuperBuilder
@Getter
@Setter
@EqualsAndHashCode(callSuper = true)
public class BucketWithListsDTO extends BucketDTO {
	private Long autocompleteId;
	private Long autocorrectionId;
	private Set<Long> datasourceIds;
	private Set<Long> languageIds;
	private Long defaultLanguageId;
	/**
	 * @deprecated Query Analysis, with Annotator and Rule, will be removed in
	 *             a future release. Use {@link #autocompleteId} for
	 *             autocompletion and {@link #autocorrectionId} for spelling
	 *             correction.
	 */
	@Deprecated(forRemoval = true)
	@Description("Deprecated: use autocompleteId and autocorrectionId instead")
	private Long queryAnalysisId;
	private Long ragConfigurationChat;
	private Long ragConfigurationChatTool;
	private Long ragConfigurationSimpleGenerate;
	private Long searchConfigId;
	private Set<Long> suggestionCategoryIds;
	private Set<Long> tabIds;
}
