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

package io.openk9.datasource.service.exception;

/**
 * Thrown when an analyzer would be saved with a tokenizer, char filters or
 * token filters while its type is not {@code custom}: OpenSearch builds an
 * analyzer from those parts only when it is custom.
 */
public class InvalidAnalyzerConfigurationException extends RuntimeException {

	/**
	 * Creates the exception for the analyzer that cannot take the parts.
	 *
	 * @param analyzerName the name of the analyzer
	 * @param type the type the analyzer has, or would have once saved
	 */
	public InvalidAnalyzerConfigurationException(String analyzerName, String type) {
		super(String.format(
			"Analyzer [%s] is of type [%s]: only a custom analyzer can have "
				+ "a tokenizer, char filters or token filters",
			analyzerName, type));
	}

}
