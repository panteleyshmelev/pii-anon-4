# app/core/identity_resolver.py

import json
import os
import re
from collections import defaultdict
from typing import Dict, List, Tuple
from filelock import FileLock

# --- N-GRAMS & JACCARD SIMILARITY FUNCTIONS ---
def get_ngrams(text: str, n: int = 2) -> set:
    text = f" {text.lower()} "
    return {text[i:i+n] for i in range(len(text) - n + 1)}

def jaccard_similarity(s1: str, s2: str) -> float:
    ngrams1 = get_ngrams(s1)
    ngrams2 = get_ngrams(s2)
    intersection = ngrams1.intersection(ngrams2)
    union = ngrams1.union(ngrams2)
    if not union:
        return 1.0 if not intersection else 0.0
    return len(intersection) / len(union)

# --- Phone Number Normalization Function ---
def normalize_phone_number(number_str: str) -> str:
    digits = re.sub(r'\D', '', number_str)
    if len(digits) == 8:
        return f"65{digits}"
    elif len(digits) == 10 and digits.startswith("65"):
        return digits
    else:
        return digits

# --- Main Resolution Logic Class ---
class IdentityStore:
    def __init__(self, store_path="data/identity_store.json", cluster_path="data/clusters.json"):
        self.store_path = store_path
        self.cluster_path = cluster_path
        self.lock = FileLock(f"{self.store_path}.lock")
        self.store = {}
        self.clusters = {}
        self._pii_lookup = {}

    def _load_json(self, path):
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return {}
        with open(path, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}

    def _build_lookup_index(self):
        self._pii_lookup = {}
        persons = self.store.get("persons", {})
        for person_id, data in persons.items():
            for pii_type, values_dict in data.items():
                if isinstance(values_dict, dict):
                    for value in values_dict.values():
                        if pii_type == "phones":
                            self._pii_lookup[normalize_phone_number(value)] = person_id
                        else:
                            self._pii_lookup[value.lower()] = person_id

    def _get_next_person_id(self):
        metadata = self.store.setdefault("_metadata", {})
        last_index = metadata.get("last_person_index", -1)
        next_index = last_index + 1
        metadata["last_person_index"] = next_index
        return f"PERSON_{next_index}"

    def resolve_and_update(self, grouped_pii: Dict) -> Dict[str, str]:
        with self.lock:
            self.store = self._load_json(self.store_path)
            self.clusters = self._load_json(self.cluster_path)
            self._build_lookup_index()
            document_masking_map = {}
            for temp_person_id, pii_data in grouped_pii.get("persons", {}).items():
                matched_person_id = self._find_match(pii_data)
                if not matched_person_id:
                    matched_person_id = self._get_next_person_id()
                    self.store.setdefault("persons", {})[matched_person_id] = {}
                person_placeholders = self._merge_person_pii(matched_person_id, pii_data)
                document_masking_map.update(person_placeholders)
            unlinked_placeholders = self._process_unlinked_pii(grouped_pii.get("unlinked_pii", {}))
            document_masking_map.update(unlinked_placeholders)
            self._save_json(self.store_path, self.store)
            self._save_json(self.cluster_path, self.clusters)
        return document_masking_map

    def _find_match(self, new_pii_data: Dict) -> str | None:
        # 1. Exact match on high-certainty fields (including names)
        for pii_type in ["names", "emails", "nrics", "ssns", "dobs"]:
            for value in new_pii_data.get(pii_type, []):
                if value.lower() in self._pii_lookup:
                    return self._pii_lookup[value.lower()]

        # 2. Exact match on normalized phone numbers
        for phone_value in new_pii_data.get("phones", []):
            normalized_phone = normalize_phone_number(phone_value)
            if normalized_phone in self._pii_lookup:
                return self._pii_lookup[normalized_phone]
        
        # 3. Fuzzy match on names (only if no exact matches were found)
        for new_name in new_pii_data.get("names", []):
            for existing_person_id, existing_data in self.store.get("persons", {}).items():
                if 'names' in existing_data and isinstance(existing_data['names'], dict):
                    for existing_name in existing_data['names'].values():
                        if jaccard_similarity(new_name, existing_name) > 0.6:
                            self.clusters.setdefault(existing_person_id, []).append(f"Fuzzy matched '{new_name}' with '{existing_name}' (Jaccard)")
                            return existing_person_id
        return None

    def _merge_person_pii(self, person_id: str, pii_data: Dict) -> Dict[str, str]:
        person_profile = self.store["persons"][person_id]
        placeholders = {}
        for pii_type, values in pii_data.items():
            if not isinstance(values, list): continue
            
            pii_type_plural = pii_type if pii_type.endswith('s') else pii_type + "s"
            
            if pii_type_plural not in person_profile:
                person_profile[pii_type_plural] = {}
            
            # --- START: CORRECTED LOGIC ---
            # Create a case-insensitive set of existing values for checking
            existing_values_lower = {v.lower() for v in person_profile[pii_type_plural].values()}
            
            for value in values:
                # Check if the new value (in lowercase) is already in our set
                if value.lower() not in existing_values_lower:
                    current_index = len(person_profile[pii_type_plural])
                    placeholder = f"[{person_id}_{pii_type.upper()}_{current_index}]"
                    person_profile[pii_type_plural][placeholder] = value
                    
                    # Update the live lookup index for the next iteration
                    if pii_type_plural == "phones":
                        self._pii_lookup[normalize_phone_number(value)] = person_id
                    else:
                        self._pii_lookup[value.lower()] = person_id
                    
                    placeholders[value] = placeholder
            # --- END: CORRECTED LOGIC ---
            
        return placeholders

    def _process_unlinked_pii(self, unlinked_data: Dict) -> Dict[str, str]:
        placeholders = {}
        unlinked_store = self.store.setdefault("unlinked_pii", {})
        metadata = self.store.setdefault("_metadata", {})
        counters = metadata.setdefault("unlinked_pii_counters", {})
        
        for pii_type, values in unlinked_data.items():
            if not isinstance(values, list): continue
            unlinked_store.setdefault(pii_type, {})
            existing_values = set(unlinked_store[pii_type].values())
            for value in values:
                if value not in existing_values:
                    current_index = counters.get(pii_type.upper(), 0)
                    placeholder = f"[UNMATCHED_{pii_type.upper()}_{current_index}]"
                    unlinked_store[pii_type][placeholder] = value
                    placeholders[value] = placeholder
                    counters[pii_type.upper()] = current_index + 1
        return placeholders

    def _save_json(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)