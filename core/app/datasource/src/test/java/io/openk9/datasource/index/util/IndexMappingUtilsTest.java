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

package io.openk9.datasource.index.util;

import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import jakarta.inject.Inject;

import io.openk9.datasource.TestUtils;
import io.openk9.datasource.index.model.MappingsKey;
import io.openk9.datasource.model.Analyzer;
import io.openk9.datasource.model.CharFilter;
import io.openk9.datasource.model.DocType;
import io.openk9.datasource.model.DocTypeField;
import io.openk9.datasource.model.FieldType;
import io.openk9.datasource.model.TokenFilter;
import io.openk9.datasource.model.Tokenizer;
import io.openk9.datasource.model.dto.base.AnalyzerDTO;
import io.openk9.datasource.model.dto.base.CharFilterDTO;
import io.openk9.datasource.model.dto.base.DocTypeDTO;
import io.openk9.datasource.model.dto.base.TokenFilterDTO;
import io.openk9.datasource.model.dto.base.TokenizerDTO;
import io.openk9.datasource.model.dto.request.AnalyzerWithListsDTO;
import io.openk9.datasource.model.dto.request.DocTypeFieldWithAnalyzerDTO;
import io.openk9.datasource.service.AnalyzerService;
import io.openk9.datasource.service.CharFilterService;
import io.openk9.datasource.service.DocTypeService;
import io.openk9.datasource.service.TokenFilterService;
import io.openk9.datasource.service.TokenizerService;

import io.quarkus.test.junit.QuarkusTest;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import org.hibernate.reactive.mutiny.Mutiny;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Assertions;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

@QuarkusTest
public class IndexMappingUtilsTest {

	@Inject
	Mutiny.SessionFactory sessionFactory;
	@Inject
	AnalyzerService analyzerService;
	@Inject
	CharFilterService charFilterService;
	@Inject
	TokenFilterService tokenFilterService;
	@Inject
	TokenizerService tokenizerService;
	@Inject
	DocTypeService docTypeService;

	private Analyzer indexAnalyzer;
	private Analyzer searchAnalyzer;
	private Tokenizer tokenizer;
	private TokenFilter tokenFilter;
	private CharFilter charFilter;
	private DocType docTypeWithBothAnalyzers;
	private DocType docTypeWithOnlyAnalyzer;

	@BeforeEach
	void setUp() {
		tokenizer = tokenizerService.create(TokenizerDTO.builder()
			.name("imutest_tokenizer")
			.type("standard")
			.jsonConfig("{\"type\":\"standard\"}")
			.build()
		).await().indefinitely();

		tokenFilter = tokenFilterService.create(TokenFilterDTO.builder()
			.name("imutest_token_filter")
			.type("lowercase")
			.jsonConfig("{\"type\":\"lowercase\"}")
			.build()
		).await().indefinitely();

		charFilter = charFilterService.create(CharFilterDTO.builder()
			.name("imutest_char_filter")
			.type("html_strip")
			.jsonConfig("{\"type\":\"html_strip\"}")
			.build()
		).await().indefinitely();

		indexAnalyzer = analyzerService.create(AnalyzerDTO.builder()
			.name("imutest_index_analyzer")
			.type("custom")
			.jsonConfig("{\"type\":\"custom\"}")
			.build()
		).await().indefinitely();

		searchAnalyzer = analyzerService.create(AnalyzerWithListsDTO.builder()
			.name("imutest_search_analyzer")
			.type("custom")
			.jsonConfig("{\"type\":\"custom\"}")
			.tokenizerId(tokenizer.getId())
			.tokenFilterIds(Set.of(tokenFilter.getId()))
			.charFilterIds(Set.of(charFilter.getId()))
			.build()
		).await().indefinitely();

		docTypeWithBothAnalyzers = docTypeService.create(DocTypeDTO.builder()
			.name("imutest_both_analyzers")
			.build()
		).await().indefinitely();

		docTypeService.addDocTypeField(
			docTypeWithBothAnalyzers.getId(),
			DocTypeFieldWithAnalyzerDTO.builder()
				.name("content")
				.fieldName("content")
				.fieldType(FieldType.TEXT)
				.analyzerId(indexAnalyzer.getId())
				.searchAnalyzerId(searchAnalyzer.getId())
				.build()
		).await().indefinitely();

		docTypeWithOnlyAnalyzer = docTypeService.create(DocTypeDTO.builder()
			.name("imutest_only_analyzer")
			.build()
		).await().indefinitely();

		docTypeService.addDocTypeField(
			docTypeWithOnlyAnalyzer.getId(),
			DocTypeFieldWithAnalyzerDTO.builder()
				.name("content")
				.fieldName("content")
				.fieldType(FieldType.TEXT)
				.analyzerId(indexAnalyzer.getId())
				.build()
		).await().indefinitely();
	}

	@Test
	void docTypesToMappings() {
		Map<MappingsKey, Object> result =
			IndexMappingUtils.docTypesToMappings(List.of(defaultDocType, webDocType));
		Assertions.assertEquals(expectedJson, JsonObject.mapFrom(result));
	}

	@Test
	void mappingShouldContainSearchAnalyzerWhenSet() {
		DocType loaded = loadFullDocType(docTypeWithBothAnalyzers.getId());

		Map<MappingsKey, Object> result =
			IndexMappingUtils.docTypesToMappings(List.of(loaded));
		JsonObject json = JsonObject.mapFrom(result);

		JsonObject contentField = json
			.getJsonObject("properties")
			.getJsonObject("imutest_both_analyzers")
			.getJsonObject("properties")
			.getJsonObject("content");

		Assertions.assertEquals("text", contentField.getString("type"));
		Assertions.assertEquals(
			"imutest_index_analyzer", contentField.getString("analyzer"));
		Assertions.assertEquals(
			"imutest_search_analyzer", contentField.getString("search_analyzer"));
	}

	@Test
	void mappingShouldNotContainSearchAnalyzerWhenNull() {
		DocType loaded = loadFullDocType(docTypeWithOnlyAnalyzer.getId());

		Map<MappingsKey, Object> result =
			IndexMappingUtils.docTypesToMappings(List.of(loaded));
		JsonObject json = JsonObject.mapFrom(result);

		JsonObject contentField = json
			.getJsonObject("properties")
			.getJsonObject("imutest_only_analyzer")
			.getJsonObject("properties")
			.getJsonObject("content");

		Assertions.assertEquals("text", contentField.getString("type"));
		Assertions.assertEquals(
			"imutest_index_analyzer", contentField.getString("analyzer"));
		Assertions.assertNull(contentField.getString("search_analyzer"));
	}

	@Test
	void settingsShouldIncludeSearchAnalyzer() {
		DocType loaded = loadFullDocType(docTypeWithBothAnalyzers.getId());

		Map<String, Object> settings =
			IndexMappingUtils.docTypesToSettings(List.of(loaded));

		@SuppressWarnings("unchecked")
		Map<String, Object> analysis = (Map<String, Object>) settings.get("analysis");

		@SuppressWarnings("unchecked")
		Map<String, Object> analyzers = (Map<String, Object>) analysis.get("analyzer");

		Assertions.assertNotNull(analyzers.get("imutest_index_analyzer"),
			"index analyzer should be in settings");
		Assertions.assertNotNull(analyzers.get("imutest_search_analyzer"),
			"search analyzer should be in settings");

		@SuppressWarnings("unchecked")
		Map<String, Object> tokenizers = (Map<String, Object>) analysis.get("tokenizer");
		Assertions.assertNotNull(tokenizers,
			"tokenizers section should exist in settings");
		Assertions.assertNotNull(tokenizers.get("imutest_tokenizer"),
			"tokenizer from search analyzer should be in settings");

		@SuppressWarnings("unchecked")
		Map<String, Object> filters = (Map<String, Object>) analysis.get("filter");
		Assertions.assertNotNull(filters,
			"filters section should exist in settings");
		Assertions.assertNotNull(filters.get("imutest_token_filter"),
			"token filter from search analyzer should be in settings");

		@SuppressWarnings("unchecked")
		Map<String, Object> charFilters = (Map<String, Object>) analysis.get("char_filter");
		Assertions.assertNotNull(charFilters,
			"char_filters section should exist in settings");
		Assertions.assertNotNull(charFilters.get("imutest_char_filter"),
			"char filter from search analyzer should be in settings");
	}

	@AfterEach
	void tearDown() {
		docTypeService.deleteById(docTypeWithBothAnalyzers.getId()).await().indefinitely();
		docTypeService.deleteById(docTypeWithOnlyAnalyzer.getId()).await().indefinitely();
		analyzerService.deleteById(searchAnalyzer.getId()).await().indefinitely();
		analyzerService.deleteById(indexAnalyzer.getId()).await().indefinitely();
		charFilterService.deleteById(charFilter.getId()).await().indefinitely();
		tokenFilterService.deleteById(tokenFilter.getId()).await().indefinitely();
		tokenizerService.deleteById(tokenizer.getId()).await().indefinitely();
	}

	/**
	 * Loads a {@link DocType} through the service layer, using the same
	 * {@link DocTypeService#getDocTypesAndDocTypeFields} path that
	 * production code uses. This ensures all lazy collections
	 * (docTypeFields, subDocTypeFields, analyzer, searchAnalyzer,
	 * tokenizer, tokenFilters, charFilters) are eagerly fetched.
	 */
	private DocType loadFullDocType(long docTypeId) {
		return sessionFactory.withTransaction(s ->
			docTypeService.getDocTypesAndDocTypeFields(s, Set.of(docTypeId))
		).await().indefinitely()
			.stream().findFirst().orElseThrow();
	}

	@Test
	void should_find_no_custom_settings_in_a_template_the_doc_types_derive() {
		// the index template declares exactly what the docTypes derive, in the
		// shape OpenSearch answers it: the analysis under index, and numbers
		// as they were sent
		var declared = new JsonObject()
			.put("index", new JsonObject()
				.put("highlight", new JsonObject().put("max_analyzed_offset", 10000000))
				.put("analysis", derivedSettings().getJsonObject("analysis")));

		var custom = IndexMappingUtils.customSettingsOf(
			declared, derivedSettings().getMap());

		Assertions.assertTrue(custom.isEmpty(), custom.encode());
	}

	@Test
	void should_keep_what_a_template_declares_beyond_the_doc_types() {
		var analysis = derivedSettings().getJsonObject("analysis");

		// the analyzer the docTypes own now has another type on the template
		analysis.getJsonObject("analyzer")
			.getJsonObject("cst_analyzer")
			.put("type", "whitespace");

		// and the template defines an analyzer of its own
		analysis.getJsonObject("analyzer")
			.put("cst_mine", new JsonObject().put("type", "keyword"));

		var declared = new JsonObject()
			.put("index", new JsonObject()
				.put("number_of_replicas", "0")
				.put("max_result_window", "12345")
				.put("highlight", new JsonObject().put("max_analyzed_offset", "5000"))
				.put("analysis", analysis));

		var custom = IndexMappingUtils.customSettingsOf(
			declared, derivedSettings().getMap());

		// the requested keys and the analyzer of the template are recorded, at
		// the top like the recorded settings; the derived analyzer is not,
		// whatever the template says about it
		Assertions.assertEquals(
			new JsonObject()
				.put("index", new JsonObject()
					.put("number_of_replicas", "0")
					.put("max_result_window", "12345")
					.put("highlight", new JsonObject().put("max_analyzed_offset", "5000")))
				.put("analysis", new JsonObject()
					.put("analyzer", new JsonObject()
						.put("cst_mine", new JsonObject().put("type", "keyword")))),
			custom
		);
	}

	/**
	 * The settings {@link IndexMappingUtils#docTypesToSettings} derives from a
	 * docType whose field carries one custom analyzer.
	 */
	private static JsonObject derivedSettings() {
		return new JsonObject()
			.put("analysis", new JsonObject()
				.put("analyzer", new JsonObject()
					.put("cst_analyzer", new JsonObject()
						.put("type", "custom")
						.put("tokenizer", "standard")
						.put("filter", new JsonArray().add("lowercase"))))
				.put("filter", new JsonObject()
					.put("lowercase", new JsonObject().put("type", "lowercase"))))
			.put("index", new JsonObject()
				.put("highlight", new JsonObject().put("max_analyzed_offset", "10000000")));
	}

	// -- Static test data for the docTypesToMappings pure unit test --

	private static final Object expectedJson = TestUtils.getResourceAsJsonObject(
		"es/mappings_request.json");

	private static final DocType defaultDocType, webDocType;
	private static final DocTypeField
		complexNumber,
		realPart,
		imaginaryPart,
		title,
		titleKeyword,
		titleTrigram,
		title2,
		address,
		street,
		streetKeyword,
		streetSearchAsYouType,
		number,
		description,
		descriptionI18n,
		descriptionBase,
		descriptionBaseKeyword,
		descriptionEn,
		descriptionEnKeyword,
		descriptionDe,
		descriptionDeKeyword,
		emptyObject;

	static {
		defaultDocType = new DocType();
		defaultDocType.setName("default");

		complexNumber = new DocTypeField();
		complexNumber.setDocType(defaultDocType);
		complexNumber.setFieldName("complexNumber");
		complexNumber.setFieldType(FieldType.OBJECT);

		realPart = new DocTypeField();
		realPart.setDocType(defaultDocType);
		realPart.setFieldName("realPart");
		realPart.setFieldType(FieldType.INTEGER);
		realPart.setParentDocTypeField(complexNumber);

		imaginaryPart = new DocTypeField();
		imaginaryPart.setDocType(defaultDocType);
		imaginaryPart.setFieldName("imaginaryPart");
		imaginaryPart.setFieldType(FieldType.INTEGER);
		imaginaryPart.setParentDocTypeField(complexNumber);

		complexNumber.setSubDocTypeFields(new LinkedHashSet<>(
			List.of(realPart, imaginaryPart)));

		title = new DocTypeField();
		title.setDocType(defaultDocType);
		title.setFieldName("title");
		title.setFieldType(FieldType.TEXT);

		titleKeyword = new DocTypeField();
		titleKeyword.setDocType(defaultDocType);
		titleKeyword.setFieldName("keyword");
		titleKeyword.setFieldType(FieldType.KEYWORD);
		titleKeyword.setParentDocTypeField(title);

		titleTrigram = new DocTypeField();
		Analyzer trigram = new Analyzer();
		trigram.setName("trigram");
		trigram.setType("custom");
		titleTrigram.setDocType(defaultDocType);
		titleTrigram.setFieldName("trigram");
		titleTrigram.setFieldType(FieldType.TEXT);
		titleTrigram.setAnalyzer(trigram);
		titleTrigram.setParentDocTypeField(title);

		title.setSubDocTypeFields(new LinkedHashSet<>(List.of(titleKeyword, titleTrigram)));

		address = new DocTypeField();
		address.setDocType(defaultDocType);
		address.setFieldName("address");
		address.setFieldType(FieldType.OBJECT);

		street = new DocTypeField();
		street.setDocType(defaultDocType);
		street.setFieldName("street");
		street.setFieldType(FieldType.TEXT);
		street.setParentDocTypeField(address);

		streetKeyword = new DocTypeField();
		streetKeyword.setDocType(defaultDocType);
		streetKeyword.setFieldName("keyword");
		streetKeyword.setFieldType(FieldType.KEYWORD);
		streetKeyword.setParentDocTypeField(street);

		streetSearchAsYouType = new DocTypeField();
		streetSearchAsYouType.setDocType(defaultDocType);
		streetSearchAsYouType.setFieldName("search_as_you_type");
		streetSearchAsYouType.setFieldType(FieldType.SEARCH_AS_YOU_TYPE);
		streetSearchAsYouType.setParentDocTypeField(street);

		street.setSubDocTypeFields(
			new LinkedHashSet<>(List.of(streetKeyword, streetSearchAsYouType)));

		number = new DocTypeField();
		number.setDocType(defaultDocType);
		number.setFieldName("number");
		number.setFieldType(FieldType.INTEGER);
		number.setParentDocTypeField(address);

		address.setSubDocTypeFields(new LinkedHashSet<>(List.of(street, number)));

		webDocType = new DocType();
		webDocType.setName("web");

		title2 = new DocTypeField();
		title2.setDocType(webDocType);
		title2.setFieldName("title");
		title2.setFieldType(FieldType.TEXT);

		description = new DocTypeField();
		description.setDocType(webDocType);
		description.setFieldName("description");
		description.setFieldType(FieldType.I18N);

		descriptionBase = new DocTypeField();
		descriptionBase.setDocType(webDocType);
		descriptionBase.setFieldName("base");
		descriptionBase.setFieldType(FieldType.TEXT);
		descriptionBase.setParentDocTypeField(description);

		descriptionBaseKeyword = new DocTypeField();
		descriptionBaseKeyword.setDocType(webDocType);
		descriptionBaseKeyword.setFieldName("keyword");
		descriptionBaseKeyword.setFieldType(FieldType.KEYWORD);
		descriptionBaseKeyword.setParentDocTypeField(descriptionBase);
		descriptionBaseKeyword.setJsonConfig("{\"ignore_above\":256}");

		descriptionBase.setSubDocTypeFields(Set.of(descriptionBaseKeyword));

		descriptionI18n = new DocTypeField();
		descriptionI18n.setDocType(webDocType);
		descriptionI18n.setFieldName("i18n");
		descriptionI18n.setFieldType(FieldType.OBJECT);
		descriptionI18n.setParentDocTypeField(description);

		descriptionEn = new DocTypeField();
		descriptionEn.setDocType(webDocType);
		descriptionEn.setFieldName("en_US");
		descriptionEn.setFieldType(FieldType.TEXT);
		descriptionEn.setParentDocTypeField(descriptionI18n);

		descriptionEnKeyword = new DocTypeField();
		descriptionEnKeyword.setDocType(webDocType);
		descriptionEnKeyword.setFieldName("keyword");
		descriptionEnKeyword.setFieldType(FieldType.KEYWORD);
		descriptionEnKeyword.setParentDocTypeField(descriptionEn);
		descriptionEnKeyword.setJsonConfig("{\"ignore_above\":256}");

		descriptionEn.setSubDocTypeFields(Set.of(descriptionEnKeyword));

		descriptionDe = new DocTypeField();
		descriptionDe.setDocType(webDocType);
		descriptionDe.setFieldName("de_DE");
		descriptionDe.setFieldType(FieldType.TEXT);
		descriptionDe.setParentDocTypeField(descriptionI18n);

		descriptionDeKeyword = new DocTypeField();
		descriptionDeKeyword.setDocType(webDocType);
		descriptionDeKeyword.setFieldName("keyword");
		descriptionDeKeyword.setFieldType(FieldType.KEYWORD);
		descriptionDeKeyword.setParentDocTypeField(descriptionDe);
		descriptionDeKeyword.setJsonConfig("{\"ignore_above\":256}");

		emptyObject = new DocTypeField();
		emptyObject.setDocType(webDocType);
		emptyObject.setFieldName("emptyObject");
		emptyObject.setFieldType(FieldType.OBJECT);

		descriptionDe.setSubDocTypeFields(Set.of(descriptionDeKeyword));

		descriptionI18n.setSubDocTypeFields(new LinkedHashSet<>(List.of(
			descriptionEn, descriptionDe)));

		description.setSubDocTypeFields(new LinkedHashSet<>(List.of(
			descriptionBase, descriptionI18n)));

		defaultDocType.setDocTypeFields(new LinkedHashSet<>(List.of(
			complexNumber,
			realPart,
			imaginaryPart,
			title,
			titleKeyword,
			titleTrigram,
			address,
			street,
			streetKeyword,
			streetSearchAsYouType,
			number
		)));

		webDocType.setDocTypeFields(new LinkedHashSet<>(List.of(
			title2,
			description,
			descriptionI18n,
			descriptionBase,
			descriptionBaseKeyword,
			descriptionEn,
			descriptionEnKeyword,
			descriptionDe,
			descriptionDeKeyword,
			emptyObject
		)));
	}

	@Test
	void analysisIsAppliedWhenTheLiveIndexCarriesEveryDefinition() {
		var derived = Map.<String, Object>of(
			"analysis", Map.of("analyzer", Map.of(
				"imutest_search_analyzer", Map.of("type", "standard"))),
			"index", Map.of("highlight", Map.of("max_analyzed_offset", "10000000"))
		);

		// OpenSearch answers every setting as a string, and knows definitions
		// the docTypes do not: neither must make the comparison fail
		var live = new JsonObject()
			.put("index", new JsonObject()
				.put("number_of_replicas", "1")
				.put("analysis", new JsonObject()
					.put("analyzer", new JsonObject()
						.put("imutest_search_analyzer", new JsonObject()
							.put("type", "standard"))
						.put("somebody_elses", new JsonObject()
							.put("type", "whitespace"))
					)
				)
			);

		Assertions.assertTrue(IndexMappingUtils.isAnalysisApplied(derived, live));
	}

	@Test
	void analysisIsNotAppliedWhenADefinitionDiffers() {
		var derived = Map.<String, Object>of(
			"analysis", Map.of("analyzer", Map.of(
				"imutest_search_analyzer", Map.of("type", "standard")))
		);

		var live = new JsonObject()
			.put("index", new JsonObject()
				.put("analysis", new JsonObject()
					.put("analyzer", new JsonObject()
						.put("imutest_search_analyzer", new JsonObject()
							.put("type", "whitespace"))
					)
				)
			);

		Assertions.assertFalse(IndexMappingUtils.isAnalysisApplied(derived, live));

		Assertions.assertFalse(
			IndexMappingUtils.isAnalysisApplied(derived, new JsonObject()),
			"an index that carries no analysis at all is not aligned either");
	}

	@Test
	void derivedAnalysisNamesAreFoundWhateverShapeNamesThem() {
		var derived = Map.<String, Object>of(
			"analysis", Map.of(
				"analyzer", Map.of("imutest_search_analyzer", Map.of("type", "standard")),
				"filter", Map.of("imutest_synonym", Map.of("type", "synonym"))
			)
		);

		Assertions.assertEquals(
			Set.of("analyzer.imutest_search_analyzer"),
			IndexMappingUtils.derivedAnalysisNamesIn(derived, new JsonObject()
				.put("analysis", new JsonObject()
					.put("analyzer", new JsonObject()
						.put("imutest_search_analyzer", new JsonObject()
							.put("type", "whitespace")))))
		);

		Assertions.assertEquals(
			Set.of("filter.imutest_synonym"),
			IndexMappingUtils.derivedAnalysisNamesIn(derived, new JsonObject()
				.put("index.analysis.filter.imutest_synonym.type", "stop")),
			"the dotted form names the same definition"
		);

		Assertions.assertTrue(
			IndexMappingUtils.derivedAnalysisNamesIn(derived, new JsonObject()
				.put("analysis", new JsonObject()
					.put("filter", new JsonObject()
						.put("somebody_elses", new JsonObject()
							.put("type", "lowercase"))))
			).isEmpty(),
			"a definition the docTypes do not know is nobody else's"
		);

		Assertions.assertTrue(
			IndexMappingUtils.derivedAnalysisNamesIn(derived, new JsonObject()
				.put("index", new JsonObject().put("number_of_replicas", 2))
			).isEmpty()
		);
	}

	@Test
	void mergingSettingsKeepsWhatIsNotNamedAndDropsWhatIsNull() {
		var recorded = new JsonObject()
			.put("index", new JsonObject()
				.put("number_of_replicas", 2)
				.put("max_result_window", 12345)
			);

		var merged = IndexMappingUtils.mergeSettings(
			recorded,
			new JsonObject().put("index", new JsonObject()
				.put("max_result_window", 999)
				.putNull("number_of_replicas")
			)
		);

		var index = merged.getJsonObject("index");

		Assertions.assertEquals(999, index.getInteger("max_result_window"));
		Assertions.assertFalse(
			index.containsKey("number_of_replicas"),
			"null puts a setting back to its default, so it stops being recorded");
		Assertions.assertFalse(
			merged.encode().contains("null"),
			"a recorded null would end up in the generated index template");

		Assertions.assertEquals(
			2,
			IndexMappingUtils
				.mergeSettings(recorded, new JsonObject().put("index", new JsonObject()
					.put("max_result_window", 999)))
				.getJsonObject("index")
				.getInteger("number_of_replicas"),
			"a key the document does not name is left alone"
		);
	}

	@Test
	void mergeSettingsLeavesNoEmptyBranchBehind() {
		var recorded = new JsonObject().put("analysis", new JsonObject()
			.put("filter", new JsonObject()
				.put("mine", new JsonObject().put("type", "lowercase"))));

		var merged = IndexMappingUtils.mergeSettings(
			recorded,
			new JsonObject().put("analysis", new JsonObject()
				.put("filter", new JsonObject().putNull("mine")))
		);

		Assertions.assertFalse(
			merged.containsKey("analysis"),
			"the branches a removal emptied must go with it, or what is "
				+ "recorded keeps them for good: " + merged.encode());
	}

	@Test
	void mergeSettingsKeepsABranchThatStillHoldsSomething() {
		var recorded = new JsonObject().put("analysis", new JsonObject()
			.put("filter", new JsonObject()
				.put("mine", new JsonObject().put("type", "lowercase"))
				.put("yours", new JsonObject().put("type", "uppercase"))));

		var merged = IndexMappingUtils.mergeSettings(
			recorded,
			new JsonObject().put("analysis", new JsonObject()
				.put("filter", new JsonObject().putNull("mine")))
		);

		var filter = merged.getJsonObject("analysis").getJsonObject("filter");

		Assertions.assertFalse(filter.containsKey("mine"));
		Assertions.assertTrue(filter.containsKey("yours"));
	}

	@Test
	void withoutAnalysisLeavesWhatAnOpenIndexAccepts() {
		var settings = Map.<String, Object>of(
			"analysis", Map.of("analyzer", Map.of("x", Map.of("type", "standard"))),
			"index", Map.of("highlight", Map.of("max_analyzed_offset", "10000000"))
		);

		var remainder = IndexMappingUtils.withoutAnalysis(settings);

		Assertions.assertFalse(remainder.containsKey("analysis"));
		Assertions.assertTrue(remainder.containsKey("index"));
		Assertions.assertTrue(
			settings.containsKey("analysis"), "the original is not modified");
	}

}
