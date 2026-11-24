/*
 * Copyright (C) 2020-present SMC Treviso s.r.l. All rights reserved.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published
 * by the Free Software Foundation, either version 3 of the License, or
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

package io.openk9.datasource.service;

import java.util.Set;
import jakarta.inject.Inject;
import jakarta.persistence.NoResultException;

import io.openk9.datasource.model.Analyzer;
import io.openk9.datasource.model.dto.base.AnalyzerDTO;
import io.openk9.datasource.model.dto.base.CharFilterDTO;
import io.openk9.datasource.model.dto.base.TokenFilterDTO;
import io.openk9.datasource.model.dto.base.TokenizerDTO;
import io.openk9.datasource.model.dto.request.AnalyzerWithListsDTO;
import io.openk9.datasource.service.exception.InvalidAnalyzerConfigurationException;

import io.quarkus.test.junit.QuarkusTest;
import org.hibernate.reactive.mutiny.Mutiny;
import org.junit.jupiter.api.Assertions;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.junit.jupiter.api.function.Executable;

/**
 * Only a custom analyzer can have a tokenizer, char filters and token
 * filters: every write path must refuse them on any other type, and must
 * drop them when an analyzer stops being custom. Every write path must also
 * refuse a jsonConfig that does not declare the type of the analyzer, since
 * OpenSearch takes the type from there.
 */
@QuarkusTest
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
public class AnalyzerCustomTypeTest {

	private static final String PREFIX = "AnalyzerCustomTypeTest - ";
	private static final String CHAR_FILTER = PREFIX + "char filter";
	private static final String TOKEN_FILTER = PREFIX + "token filter";
	private static final String TOKENIZER = PREFIX + "tokenizer";
	private static final String ADD_CHAR_FILTER = PREFIX + "add char filter";
	private static final String ADD_TOKEN_FILTER = PREFIX + "add token filter";
	private static final String BIND_TOKENIZER = PREFIX + "bind tokenizer";
	private static final String CREATE_EMPTY_LISTS = PREFIX + "create empty lists";
	private static final String CREATE_OTHER_TYPE = PREFIX + "create other type";
	private static final String CREATE_WITH_CHAR_FILTERS = PREFIX + "create char filters";
	private static final String CREATE_WITH_TOKEN_FILTERS = PREFIX + "create token filters";
	private static final String CREATE_WITH_TOKENIZER = PREFIX + "create tokenizer";
	private static final String CREATE_WITHOUT_TYPE = PREFIX + "create without type";
	private static final String PATCH = PREFIX + "patch";
	private static final String PATCH_KEEPS_TYPE = PREFIX + "patch keeps type";
	private static final String PATCH_KEEPS_JSON_CONFIG = PREFIX + "patch keeps json config";
	private static final String PATCH_WITH_LISTS = PREFIX + "patch with lists";
	private static final String PATCH_WITH_LISTS_KEEPS_JSON_CONFIG =
		PREFIX + "patch with lists keeps json config";
	private static final String PATCH_TO_CUSTOM_WITH_PARTS = PREFIX + "patch to custom with parts";
	private static final String TO_CUSTOM = PREFIX + "to custom";
	private static final String TO_CUSTOM_WITH_PARTS = PREFIX + "to custom with parts";
	private static final String UPDATE = PREFIX + "update";
	private static final String UPDATE_OTHER_TYPE = PREFIX + "update other type";
	private static final String UPDATE_REJECTED = PREFIX + "update rejected";
	private static final String UPDATE_WITH_LISTS = PREFIX + "update with lists";
	private static final String CUSTOM = "custom";
	private static final String STANDARD = "standard";
	private static final String FILTER_TYPE = "lowercase";
	private static final String JSON_CONFIG = "{}";
	private static final String PARTS_REFUSED = "only a custom analyzer";
	private static final String TYPE_REFUSED = "its jsonConfig must declare";
	private static final String PUBLIC = "public";

	@Inject
	AnalyzerService analyzerService;
	@Inject
	CharFilterService charFilterService;
	@Inject
	Mutiny.SessionFactory sessionFactory;
	@Inject
	TokenFilterService tokenFilterService;
	@Inject
	TokenizerService tokenizerService;

	@Test
	@Order(1)
	void setup() {
		charFilterService.create(CharFilterDTO.builder()
			.name(CHAR_FILTER)
			.type(FILTER_TYPE)
			.jsonConfig(JSON_CONFIG)
			.build()
		).await().indefinitely();

		tokenFilterService.create(TokenFilterDTO.builder()
			.name(TOKEN_FILTER)
			.type(FILTER_TYPE)
			.jsonConfig(JSON_CONFIG)
			.build()
		).await().indefinitely();

		tokenizerService.create(TokenizerDTO.builder()
			.name(TOKENIZER)
			.type(FILTER_TYPE)
			.jsonConfig(JSON_CONFIG)
			.build()
		).await().indefinitely();
	}

	@Test
	@Order(2)
	void should_reject_creating_non_custom_analyzer_with_char_filters() {
		var dto = AnalyzerWithListsDTO.builder()
			.name(CREATE_WITH_CHAR_FILTERS)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.charFilterIds(Set.of(charFilterId()))
			.build();

		assertRefused(PARTS_REFUSED, () -> analyzerService.create(dto).await().indefinitely());
	}

	@Test
	@Order(3)
	void should_reject_creating_non_custom_analyzer_with_token_filters() {
		var dto = AnalyzerWithListsDTO.builder()
			.name(CREATE_WITH_TOKEN_FILTERS)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.build();

		assertRefused(PARTS_REFUSED, () -> analyzerService.create(dto).await().indefinitely());
	}

	@Test
	@Order(4)
	void should_reject_creating_non_custom_analyzer_with_tokenizer() {
		var dto = AnalyzerWithListsDTO.builder()
			.name(CREATE_WITH_TOKENIZER)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.tokenizerId(tokenizerId())
			.build();

		assertRefused(PARTS_REFUSED, () -> analyzerService.create(dto).await().indefinitely());
	}

	@Test
	@Order(5)
	void should_create_non_custom_analyzer_with_empty_lists() {
		// the admin-ui sends empty lists for a non custom analyzer
		var created = analyzerService.create(AnalyzerWithListsDTO.builder()
			.name(CREATE_EMPTY_LISTS)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.charFilterIds(Set.of())
			.tokenFilterIds(Set.of())
			.build()
		).await().indefinitely();

		assertNoParts(load(created.getId()));
	}

	@Test
	@Order(6)
	void should_reject_updating_with_lists_to_non_custom_with_filters() {
		// a custom analyzer with every part
		var analyzerId = createCustomWithAllParts(UPDATE_REJECTED);

		// the update keeps the filters while leaving custom
		var dto = AnalyzerWithListsDTO.builder()
			.name(UPDATE_REJECTED)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.build();

		assertRefused(
			PARTS_REFUSED, () -> analyzerService.update(analyzerId, dto).await().indefinitely());

		// nothing changed
		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(7)
	void should_drop_parts_updating_with_lists_to_non_custom() {
		var analyzerId = createCustomWithAllParts(UPDATE_WITH_LISTS);

		analyzerService.update(analyzerId, AnalyzerWithListsDTO.builder()
			.name(UPDATE_WITH_LISTS)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.charFilterIds(Set.of())
			.tokenFilterIds(Set.of())
			.build()
		).await().indefinitely();

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(8)
	void should_drop_parts_patching_with_lists_to_non_custom() {
		var analyzerId = createCustomWithAllParts(PATCH_WITH_LISTS);

		// the lists are left out: the patch would keep them
		analyzerService.patch(analyzerId, AnalyzerWithListsDTO.builder()
			.name(PATCH_WITH_LISTS)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.build()
		).await().indefinitely();

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(9)
	void should_drop_parts_updating_to_non_custom() {
		var analyzerId = createCustomWithAllParts(UPDATE);

		analyzerService.update(analyzerId, AnalyzerDTO.builder()
			.name(UPDATE)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.build()
		).await().indefinitely();

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(10)
	void should_drop_parts_patching_to_non_custom() {
		var analyzerId = createCustomWithAllParts(PATCH);

		analyzerService.patch(analyzerId, AnalyzerDTO.builder()
			.name(PATCH)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.build()
		).await().indefinitely();

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(11)
	void should_reject_patching_with_lists_a_non_custom_analyzer_with_filters() {
		// a non custom analyzer
		var analyzerId = createStandard(PATCH_KEEPS_TYPE);

		// the patch leaves the type out, so the analyzer stays standard
		var dto = AnalyzerWithListsDTO.builder()
			.name(PATCH_KEEPS_TYPE)
			.tokenFilterIds(Set.of(tokenFilterId()))
			.build();

		assertRefused(
			PARTS_REFUSED, () -> analyzerService.patch(analyzerId, dto).await().indefinitely());

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(12)
	void should_turn_non_custom_analyzer_into_custom() {
		var analyzerId = createStandard(TO_CUSTOM);

		// 1. Make the analyzer custom
		analyzerService.update(analyzerId, AnalyzerDTO.builder()
			.name(TO_CUSTOM)
			.type(CUSTOM)
			.jsonConfig(jsonConfig(CUSTOM))
			.build()
		).await().indefinitely();

		var analyzer = load(analyzerId);
		Assertions.assertEquals(CUSTOM, analyzer.getType());
		assertNoParts(analyzer);

		// 2. Now it takes a token filter
		analyzerService.addTokenFilterToAnalyzer(analyzerId, tokenFilterId())
			.await().indefinitely();

		Assertions.assertEquals(1, load(analyzerId).getTokenFilters().size());
	}

	@Test
	@Order(13)
	void should_reject_adding_char_filter_to_non_custom_analyzer() {
		var analyzerId = createStandard(ADD_CHAR_FILTER);

		assertRefused(
			PARTS_REFUSED,
			() -> analyzerService.addCharFilterToAnalyzer(analyzerId, charFilterId())
				.await().indefinitely());

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(14)
	void should_reject_adding_token_filter_to_non_custom_analyzer() {
		var analyzerId = createStandard(ADD_TOKEN_FILTER);

		assertRefused(
			PARTS_REFUSED,
			() -> analyzerService.addTokenFilterToAnalyzer(analyzerId, tokenFilterId())
				.await().indefinitely());

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(15)
	void should_reject_binding_tokenizer_to_non_custom_analyzer() {
		var analyzerId = createStandard(BIND_TOKENIZER);

		assertRefused(
			PARTS_REFUSED,
			() -> analyzerService.bindTokenizer(analyzerId, tokenizerId())
				.await().indefinitely());

		assertNoParts(load(analyzerId));
	}

	@Test
	@Order(16)
	void should_turn_non_custom_analyzer_into_custom_with_parts() {
		var analyzerId = createStandard(TO_CUSTOM_WITH_PARTS);

		// the admin-ui changes the type and sends the parts in one call
		analyzerService.update(analyzerId, AnalyzerWithListsDTO.builder()
			.name(TO_CUSTOM_WITH_PARTS)
			.type(CUSTOM)
			.jsonConfig(jsonConfig(CUSTOM))
			.charFilterIds(Set.of(charFilterId()))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.tokenizerId(tokenizerId())
			.build()
		).await().indefinitely();

		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(17)
	void should_turn_non_custom_analyzer_into_custom_with_parts_by_patch() {
		var analyzerId = createStandard(PATCH_TO_CUSTOM_WITH_PARTS);

		// the same, as a patch
		analyzerService.patch(analyzerId, AnalyzerWithListsDTO.builder()
			.name(PATCH_TO_CUSTOM_WITH_PARTS)
			.type(CUSTOM)
			.jsonConfig(jsonConfig(CUSTOM))
			.charFilterIds(Set.of(charFilterId()))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.tokenizerId(tokenizerId())
			.build()
		).await().indefinitely();

		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(18)
	void should_reject_creating_analyzer_without_type_in_json_config() {
		// a jsonConfig without type
		var dto = AnalyzerDTO.builder()
			.name(CREATE_WITHOUT_TYPE)
			.type(STANDARD)
			.jsonConfig(JSON_CONFIG)
			.build();

		assertRefused(TYPE_REFUSED, () -> analyzerService.create(dto).await().indefinitely());

		// no jsonConfig at all
		dto.setJsonConfig(null);

		assertRefused(TYPE_REFUSED, () -> analyzerService.create(dto).await().indefinitely());
	}

	@Test
	@Order(19)
	void should_reject_creating_analyzer_with_other_type_in_json_config() {
		// OpenSearch would read the analyzer as standard, and ignore its parts
		var dto = AnalyzerWithListsDTO.builder()
			.name(CREATE_OTHER_TYPE)
			.type(CUSTOM)
			.jsonConfig(jsonConfig(STANDARD))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.build();

		assertRefused(TYPE_REFUSED, () -> analyzerService.create(dto).await().indefinitely());
	}

	@Test
	@Order(20)
	void should_reject_updating_to_other_type_than_json_config() {
		var analyzerId = createCustomWithAllParts(UPDATE_OTHER_TYPE);

		// the jsonConfig still says custom
		var dto = AnalyzerDTO.builder()
			.name(UPDATE_OTHER_TYPE)
			.type(STANDARD)
			.jsonConfig(jsonConfig(CUSTOM))
			.build();

		assertRefused(
			TYPE_REFUSED, () -> analyzerService.update(analyzerId, dto).await().indefinitely());

		// nothing changed
		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(21)
	void should_reject_patching_type_without_json_config() {
		var analyzerId = createCustomWithAllParts(PATCH_KEEPS_JSON_CONFIG);

		// the patch leaves the jsonConfig out, so it keeps saying custom
		var dto = AnalyzerDTO.builder()
			.name(PATCH_KEEPS_JSON_CONFIG)
			.type(STANDARD)
			.build();

		assertRefused(
			TYPE_REFUSED, () -> analyzerService.patch(analyzerId, dto).await().indefinitely());

		// nothing changed
		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(22)
	void should_reject_patching_with_lists_type_without_json_config() {
		var analyzerId = createCustomWithAllParts(PATCH_WITH_LISTS_KEEPS_JSON_CONFIG);

		// the same, with lists
		var dto = AnalyzerWithListsDTO.builder()
			.name(PATCH_WITH_LISTS_KEEPS_JSON_CONFIG)
			.type(STANDARD)
			.build();

		assertRefused(
			TYPE_REFUSED, () -> analyzerService.patch(analyzerId, dto).await().indefinitely());

		// nothing changed
		assertCustomWithAllParts(load(analyzerId));
	}

	@Test
	@Order(23)
	void tearDown() {
		// analyzers first: they own the links to the filters; the refused
		// creations are listed too, in case they stop being refused
		for (String name : Set.of(
			ADD_CHAR_FILTER, ADD_TOKEN_FILTER, BIND_TOKENIZER, CREATE_EMPTY_LISTS,
			CREATE_OTHER_TYPE, CREATE_WITH_CHAR_FILTERS, CREATE_WITH_TOKEN_FILTERS,
			CREATE_WITH_TOKENIZER, CREATE_WITHOUT_TYPE, PATCH, PATCH_KEEPS_TYPE,
			PATCH_KEEPS_JSON_CONFIG, PATCH_WITH_LISTS, PATCH_WITH_LISTS_KEEPS_JSON_CONFIG,
			PATCH_TO_CUSTOM_WITH_PARTS, TO_CUSTOM, TO_CUSTOM_WITH_PARTS, UPDATE,
			UPDATE_OTHER_TYPE, UPDATE_REJECTED, UPDATE_WITH_LISTS)) {

			analyzerService.findByName(PUBLIC, name)
				.onFailure(NoResultException.class)
				.recoverWithNull()
				.onItem()
				.ifNotNull()
				.transformToUni(analyzer -> analyzerService.deleteById(analyzer.getId()))
				.await().indefinitely();
		}

		charFilterService.deleteById(charFilterId()).await().indefinitely();
		tokenFilterService.deleteById(tokenFilterId()).await().indefinitely();
		tokenizerService.deleteById(tokenizerId()).await().indefinitely();
	}

	private static void assertCustomWithAllParts(Analyzer analyzer) {
		Assertions.assertEquals(CUSTOM, analyzer.getType());
		Assertions.assertEquals(1, analyzer.getCharFilters().size());
		Assertions.assertEquals(1, analyzer.getTokenFilters().size());
		Assertions.assertNotNull(analyzer.getTokenizer());
	}

	private static void assertNoParts(Analyzer analyzer) {
		Assertions.assertTrue(analyzer.getCharFilters().isEmpty());
		Assertions.assertTrue(analyzer.getTokenFilters().isEmpty());
		Assertions.assertNull(analyzer.getTokenizer());
	}

	private static void assertRefused(String reason, Executable write) {
		var exception = Assertions.assertThrows(
			InvalidAnalyzerConfigurationException.class, write);

		Assertions.assertTrue(
			exception.getMessage().contains(reason), exception.getMessage());
	}

	private static String jsonConfig(String type) {
		return "{\"type\":\"" + type + "\"}";
	}

	private long charFilterId() {
		return charFilterService.findByName(PUBLIC, CHAR_FILTER)
			.await().indefinitely().getId();
	}

	private long createCustomWithAllParts(String name) {
		var analyzer = analyzerService.create(AnalyzerWithListsDTO.builder()
			.name(name)
			.type(CUSTOM)
			.jsonConfig(jsonConfig(CUSTOM))
			.charFilterIds(Set.of(charFilterId()))
			.tokenFilterIds(Set.of(tokenFilterId()))
			.tokenizerId(tokenizerId())
			.build()
		).await().indefinitely();

		return analyzer.getId();
	}

	private long createStandard(String name) {
		var analyzer = analyzerService.create(AnalyzerDTO.builder()
			.name(name)
			.type(STANDARD)
			.jsonConfig(jsonConfig(STANDARD))
			.build()
		).await().indefinitely();

		return analyzer.getId();
	}

	private Analyzer load(long analyzerId) {
		return sessionFactory.withTransaction(PUBLIC, (s, t) ->
			analyzerService.findById(s, analyzerId)
				.call(analyzer -> s.fetch(analyzer.getCharFilters()))
				.call(analyzer -> s.fetch(analyzer.getTokenFilters()))
		).await().indefinitely();
	}

	private long tokenFilterId() {
		return tokenFilterService.findByName(PUBLIC, TOKEN_FILTER)
			.await().indefinitely().getId();
	}

	private long tokenizerId() {
		return tokenizerService.findByName(PUBLIC, TOKENIZER)
			.await().indefinitely().getId();
	}

}
