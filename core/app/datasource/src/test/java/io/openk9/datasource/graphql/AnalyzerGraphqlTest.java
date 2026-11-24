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

package io.openk9.datasource.graphql;

import static io.smallrye.graphql.client.core.Argument.arg;
import static io.smallrye.graphql.client.core.Argument.args;
import static io.smallrye.graphql.client.core.Document.document;
import static io.smallrye.graphql.client.core.Field.field;
import static io.smallrye.graphql.client.core.InputObject.inputObject;
import static io.smallrye.graphql.client.core.InputObjectField.prop;
import static io.smallrye.graphql.client.core.Operation.operation;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import jakarta.inject.Inject;

import io.openk9.datasource.model.dto.base.AnalyzerDTO;
import io.openk9.datasource.model.dto.base.TokenFilterDTO;
import io.openk9.datasource.service.AnalyzerService;
import io.openk9.datasource.service.TokenFilterService;

import io.quarkus.test.junit.QuarkusTest;
import io.smallrye.graphql.client.GraphQLClient;
import io.smallrye.graphql.client.core.OperationType;
import io.smallrye.graphql.client.dynamic.api.DynamicGraphQLClient;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * The GraphQL mutations refuse to give a non custom analyzer a token
 * filter, and tell the caller why.
 */
@QuarkusTest
public class AnalyzerGraphqlTest {

	private static final String PREFIX = "AnalyzerGraphqlTest - ";
	private static final String ANALYZER = PREFIX + "standard analyzer";
	private static final String NEW_ANALYZER = PREFIX + "new analyzer";
	private static final String TOKEN_FILTER = PREFIX + "token filter";
	private static final String ADD_TOKEN_FILTER_TO_ANALYZER = "addTokenFilterToAnalyzer";
	private static final String ANALYZER_WITH_LISTS = "analyzerWithLists";
	private static final String ANALYZER_WITH_LISTS_DTO = "analyzerWithListsDTO";
	private static final String ENTITY = "entity";
	private static final String FIELD = "field";
	private static final String FIELD_VALIDATORS = "fieldValidators";
	private static final String ID = "id";
	private static final String JSON_CONFIG = "jsonConfig";
	private static final String LEFT = "left";
	private static final String MESSAGE = "message";
	private static final String NAME = "name";
	private static final String ONLY_CUSTOM = "only a custom analyzer";
	private static final String STANDARD_JSON_CONFIG = "{\"type\":\"standard\"}";
	private static final String CUSTOM_JSON_CONFIG = "{\"type\":\"custom\"}";
	private static final String TYPE_NOT_IN_JSON_CONFIG = "its jsonConfig must declare";
	private static final String STANDARD = "standard";
	private static final String TOKEN_FILTER_ID = "tokenFilterId";
	private static final String TOKEN_FILTER_IDS = "tokenFilterIds";
	private static final String TYPE = "type";

	@Inject
	AnalyzerService analyzerService;

	@Inject
	@GraphQLClient("openk9-dynamic")
	DynamicGraphQLClient graphQLClient;

	@Inject
	TokenFilterService tokenFilterService;

	private long analyzerId;
	private long tokenFilterId;

	@BeforeEach
	void setup() {
		tokenFilterId = tokenFilterService.create(TokenFilterDTO.builder()
			.name(TOKEN_FILTER)
			.type("lowercase")
			.jsonConfig("{}")
			.build()
		).await().indefinitely().getId();

		analyzerId = analyzerService.create(AnalyzerDTO.builder()
			.name(ANALYZER)
			.type(STANDARD)
			.jsonConfig(STANDARD_JSON_CONFIG)
			.build()
		).await().indefinitely().getId();
	}

	@AfterEach
	void tearDown() {
		analyzerService.deleteById(analyzerId).await().indefinitely();
		tokenFilterService.deleteById(tokenFilterId).await().indefinitely();
	}

	@Test
	void should_explain_why_analyzer_with_lists_is_refused() throws Exception {
		var mutation = document(
			operation(
				OperationType.MUTATION,
				field(
					ANALYZER_WITH_LISTS,
					args(
						arg(
							ANALYZER_WITH_LISTS_DTO,
							inputObject(
								prop(NAME, NEW_ANALYZER),
								prop(TYPE, STANDARD),
								prop(JSON_CONFIG, STANDARD_JSON_CONFIG),
								prop(TOKEN_FILTER_IDS, List.of(tokenFilterId))
							)
						)
					),
					field(ENTITY, field(ID)),
					field(FIELD_VALIDATORS, field(FIELD), field(MESSAGE))
				)
			)
		);

		var response = graphQLClient.executeSync(mutation);

		// no analyzer, and a field validator that tells why
		var result = response.getData().getJsonObject(ANALYZER_WITH_LISTS);
		assertTrue(result.isNull(ENTITY));
		assertTrue(result.getJsonArray(FIELD_VALIDATORS).stream()
			.map(validator -> validator.asJsonObject().getString(MESSAGE))
			.anyMatch(message -> message.contains(ONLY_CUSTOM)));
	}

	@Test
	void should_explain_why_analyzer_with_other_type_in_json_config_is_refused()
		throws Exception {

		// OpenSearch would read the analyzer as custom
		var mutation = document(
			operation(
				OperationType.MUTATION,
				field(
					ANALYZER_WITH_LISTS,
					args(
						arg(
							ANALYZER_WITH_LISTS_DTO,
							inputObject(
								prop(NAME, NEW_ANALYZER),
								prop(TYPE, STANDARD),
								prop(JSON_CONFIG, CUSTOM_JSON_CONFIG)
							)
						)
					),
					field(ENTITY, field(ID)),
					field(FIELD_VALIDATORS, field(FIELD), field(MESSAGE))
				)
			)
		);

		var response = graphQLClient.executeSync(mutation);

		var result = response.getData().getJsonObject(ANALYZER_WITH_LISTS);
		assertTrue(result.isNull(ENTITY));
		assertTrue(result.getJsonArray(FIELD_VALIDATORS).stream()
			.map(validator -> validator.asJsonObject().getString(MESSAGE))
			.anyMatch(message -> message.contains(TYPE_NOT_IN_JSON_CONFIG)));
	}

	@Test
	void should_explain_why_adding_token_filter_is_refused() throws Exception {
		var mutation = document(
			operation(
				OperationType.MUTATION,
				field(
					ADD_TOKEN_FILTER_TO_ANALYZER,
					args(
						arg(ID, analyzerId),
						arg(TOKEN_FILTER_ID, tokenFilterId)
					),
					field(LEFT, field(ID))
				)
			)
		);

		var response = graphQLClient.executeSync(mutation);

		// the error carries the reason, not a generic server error
		assertTrue(response.hasError());
		assertTrue(response.getErrors().stream()
			.anyMatch(error -> error.getMessage().contains(ONLY_CUSTOM)));
	}

}
