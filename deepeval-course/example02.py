"""
example02 - 

Author: 骆昊
Version: 0.0.1
"""
import pandas as pd

from deepeval.dataset import Golden, EvaluationDataset


df = pd.read_csv("datasets/rag_eval_dataset.csv")

goldens = []

for _, row in df.iterrows():
    golden = Golden(
        input=row["input"],
        expected_output=row["expected_output"],
        context=[row["context"]],
        additional_metadata={
            "id": row["id"],
            "category": row["category"],
            "difficulty": row["difficulty"]
        }
    )
    goldens.append(golden)


dataset = EvaluationDataset(goldens=goldens)
print("Golden 数量:", len(dataset.goldens))
