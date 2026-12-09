var ItemEdit;

function Edit_Init(Controller, func) {

    $('.edit-dialog').dialog({
        title: 'Редактирование критерия', width: 680, dialogClass: 'dialog-work', autoOpen: false, modal: true, buttons: [
            {
                text: 'Применить', click: function () {
                    $(this).dialog('close');
                    let vl = { IdEmp: ItemEdit.closest('table').attr('a'), Value: $('#ItemValue').val(), Key: ItemEdit.attr('key'), Anno: $('#ItemAnno').val() };
                    if ($('#ItemValue').attr('type') == 'checkbox') {
                        vl.Value = $('#ItemValue').prop('checked') ? 1 : 0;
                    }
                    
                    //console.log(vl);return;
                    SendModel(Controller, vl, function (res) {
                        res = res.obj;
                        //console.log(res);
                        ItemEdit.text(res.value);
                        ItemEdit.next().text(res.itogo);
                        ItemEdit.next().next().find('pre').text(vl.Anno);
                        func(res);
                    });
                }
            },
            {
                text: 'Закрыть', click: function () {
                    $(this).dialog('close');
                    ItemEdit.closest('tr').removeClass('edit-active');
                }
            }]
    });


 //   $('#ItemValue').InputNumber();
    $('#ItemValue').keypress(function (event) {
        if (event.charCode > 47 && event.charCode < 58) return true;
        if ($(this).is('[float]') && (event.charCode == 44 || event.charCode==46)) return true;
        return false;
    });



}


function Edit_Activate() {

    $('.pp-edit').click(function () {
        ItemEdit = $(this);
        let vl = ItemEdit.text();


        if (ItemEdit.attr('special') == 'bool') {
            $('#ItemValue').attr('type', 'checkbox')
            $('#ItemValue').prop('checked', vl=='1');
        }
        else {
            $('#ItemValue').attr('type', 'text')
            $('#ItemValue').val(vl);
            if (ItemEdit.attr('float') == 'true') $('#ItemValue').attr('float', 'true')
        }
        $('#ItemValue').select();


        $('#ItemAnno').val(ItemEdit.next().next().find('pre').text());

        $('.edit-note').text(ItemEdit.attr('note'));
        $('.edit-unit').text(ItemEdit.attr('unit'));
        $('.edit-price').text(ItemEdit.attr('price'));
        $('.edit-text').text(ItemEdit.prev().prev().text() + '. ' + ItemEdit.attr('tt'));

        if (ItemEdit.attr('dop') != '') {
            $('.dop-block').show();
            $('.dop-block').find('td').eq(0).text(ItemEdit.attr('dop'));
        }
        else {
            $('.dop-block').hide();
        }


        $('.edit-dialog').dialog('open');
    });
}

