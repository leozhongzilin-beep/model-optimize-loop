#!/bin/bash
set -e
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv
source $VENV/bin/activate

echo "=== Installing PyTorch with CUDA 12.4 ==="
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124 2>&1 | tail -10

echo "=== Installing DeepSpeed ==="
pip install deepspeed 2>&1 | tail -10

echo "=== Verify installations ==="
python -c "import torch; print('PyTorch:', torch.__version__); print('CUDA:', torch.cuda.is_available()); print('Devices:', torch.cuda.device_count())"
python -c "import deepspeed; print('DeepSpeed:', deepspeed.__version__)"

echo "=== DONE ==="
