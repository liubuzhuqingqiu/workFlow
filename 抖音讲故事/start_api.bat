@echo off
echo 正在启动 GPT-SoVITS API 服务器...
cd /d "E:\GPT-SoVITS-v2pro-20250604\GPT-SoVITS-v2pro-20250604"
python api_v2.py -a 127.0.0.1 -p 9880 -c "GPT_SoVITS\configs\tts_infer.yaml"
pause
