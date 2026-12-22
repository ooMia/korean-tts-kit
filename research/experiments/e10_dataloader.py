"""원본 런북의 num_workers=0, prefetch=10 조합을 공식 train_utils.py 와 같은 방식으로 DataLoader 에 넣는다."""
import warnings

warnings.filterwarnings("ignore", message="Failed to initialize NumPy")
import torch
from torch.utils.data import DataLoader, IterableDataset


class One(IterableDataset):
    def __iter__(self):
        yield torch.zeros(1)


for workers, prefetch in ((0, 10), (1, 10), (0, None)):
    try:
        DataLoader(One(), batch_size=None, num_workers=workers, prefetch_factor=prefetch)
        print(f"num_workers={workers} prefetch={prefetch}: 정상")
    except ValueError as e:
        print(f"num_workers={workers} prefetch={prefetch}: ValueError {str(e)[:70]}")
