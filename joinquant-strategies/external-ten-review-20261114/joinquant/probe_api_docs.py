print('CREATE_DOC',inspect.getdoc(create_backtest))
print('GET_DOC',inspect.getdoc(get_backtest))
print('OWN_OUTPUT_FILES',[name for name in os.listdir('.') if name.startswith('extten_S01_DMA_smoke')])
